import engine_service
import provision_level
import master_term

import shutil
import subprocess
import re
import json
import signal
import shlex


import os, sys
from time import sleep, monotonic, monotonic_ns
from csv import reader
from pyOSC3 import OSCServer, OSCClient, OSCMessage, OSCError, decodeOSC
from sync_node import SyncState, EventScheduler
import atexit
import socket
import threading
import uuid
import queue

from store import Store
import identity
import manifest
import fetcher
import pointfield
import relay
import groups as group_protocol
import paramgen
import asset_slots
import audio_config
import log_config
import wifi_config
import nodelog
import node_protocol
import version_identity
import io_control
import io_stream
import performance_mode

BOPOS_DIR = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
ASSETS_ROOT = os.path.join(BOPOS_DIR, "assets")
NETWORK_SYS = "/sys/class/net"
PROC_DIR = "/proc"
LED_SYS = "/sys/class/leds"
HOSTNAME_RE = node_protocol.HOSTNAME_RE
HOSTNAME_HELPER = "/usr/local/sbin/bopos-set-hostname"

io_directory = os.path.join(BOPOS_DIR, "python", "io")
if io_directory not in sys.path:
    sys.path.append(io_directory)
try:
    import sys_wireless
except Exception:
    sys_wireless = None
try:
    import sys_i2c
except Exception:
    sys_i2c = None

server = OSCServer( ('', 7770) )
client = OSCClient()
client.connect( ('127.0.0.1', 6661) )
engine_client_lock = threading.Lock()


_engine_send_warned_at = 0  # monotonic_ns of the last dropped-send warning


def send_protocol_reply(reply_socket, requester, reply):
    address, values, tags = reply
    message = OSCMessage(address)
    for value, tag in zip(values, tags):
        message.append(value, tag)
    reply_socket.sendto(message.getBinary(), (requester, 5550))


def send_to_engine(message):
    """Serialize access to pyOSC3's shared bopos-to-engine client.

    The engine's localhost port (6661) is closed during the window between
    bopos.py binding the LAN listener and Pure Data opening its port, and again
    whenever the engine restarts. A send in that window raises
    ConnectionRefusedError (Errno 111). That must never escape into a caller:
    ConnectionRefusedError is an OSError, and an unwrapped raise inside a LAN
    handler propagated up to lan_listener_loop, whose `except OSError` mistook
    it for a *listener* failure and tore the LAN socket down mid-startup -- so a
    freshly-flashed node went unresponsive in the Dashboard while SSH stayed up.
    Swallow connection-level errors here (returning False) so no call site can
    leak them; deliver_engine_context redelivers durable state once the port is
    open again (see heartbeat_loop). Returns True iff the datagram was sent.

    Note: pyOSC3's OSCClient.send catches the socket error and re-raises it
    wrapped in OSCClientError, which is *not* an OSError -- so `except OSError`
    alone never caught the refusal on a real Pi (only in tests that faked a raw
    ConnectionRefusedError). We must catch pyOSC3's OSCError base too, or the
    refusal escapes and kills whatever thread issued the send (it killed the
    heartbeat thread via deliver_engine_context on a cold boot).
    """
    global _engine_send_warned_at
    with engine_client_lock:
        try:
            client.send(message)
            return True
        except (OSError, OSCError) as error:
            now = monotonic_ns()
            if now - _engine_send_warned_at > 5_000_000_000:
                print("WARNING: engine send dropped (engine not ready?):", error)
                _engine_send_warned_at = now
            return False


def notify_engine(event):
    msg = OSCMessage("/notify")
    msg.append(event, 's')
    return send_to_engine(msg)


def read_node_config(path=None):
    config = {"HB_TARGET": "255.255.255.255", "HB_RSSI": "1", "MIXER_CONTROL": None,
              "SOUNDCARD": None, "UPDATE_MODEL": "persistent", "AUDIO_CHANNELS": "2",
              "JACK_SAMPLE_RATE": "44100", "JACK_PERIOD_SIZE": "512",
              "JACK_NPERIODS": "2", "LOG_DESTINATION": "internal"}
    if path is None:
        path = os.path.join(BOPOS_DIR, "bopos.config")
    try:
        with open(path) as source:
            for line in source:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip()
                try:
                    parsed = shlex.split(value, comments=True, posix=True)
                    value = parsed[0] if len(parsed) == 1 else value
                except ValueError:
                    pass
                if key in config:
                    config[key] = value or (None if key in ("MIXER_CONTROL", "SOUNDCARD")
                                            else config[key])
    except OSError:
        pass
    return config


def active_patch_path():
    try:
        with open(os.path.join(BOPOS_DIR, "patches", "active_patch.txt")) as source:
            name = source.read().strip()
        return os.path.join(BOPOS_DIR, "patches", name) if name else None
    except OSError:
        return None


def create_manifest_modules(state=None):
    """Use the existing create grammar when an engine becomes ready.

    The bridge reads the same active manifest to enforce ownership, making a
    duplicate patch loadbang or heartbeat readiness retry a successful no-op.
    """
    patch_path = active_patch_path()
    declarations, _error = manifest.load(patch_path) if patch_path else (None, None)
    try:
        control = node_io(state)
        for row in (declarations or {}).get('io_modules', []):
            control.send_bridge('/io/create', [row['name'], row['type'], row['address']])
        control.refresh()
        return True
    except OSError as error:
        print('WARNING: manifest IO setup could not reach the bridge:', error)
        return False


def discover_primary_mac():
    interfaces = []
    try:
        result = subprocess.run(["ip", "route", "get", "1.1.1.1"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0:
            words = result.stdout.decode(errors="replace").split()
            if "dev" in words and words.index("dev") + 1 < len(words):
                interfaces.append(words[words.index("dev") + 1])
    except Exception:
        pass
    try:
        names = sorted(name for name in os.listdir(NETWORK_SYS) if name != "lo")
    except OSError:
        names = []
    for name in names:
        try:
            with open(os.path.join(NETWORK_SYS, name, "operstate")) as source:
                if source.read().strip() == "up" and name not in interfaces:
                    interfaces.append(name)
        except OSError:
            pass
    for name in names:
        if name not in interfaces:
            interfaces.append(name)
    for name in interfaces:
        try:
            with open(os.path.join(NETWORK_SYS, name, "address")) as source:
                value = source.read().strip()
                if value and value != "unknown":
                    return value
        except OSError:
            pass
    return None


def resolve_uid(argv=None):
    if argv is None:
        argv = sys.argv
    try:
        with open(os.path.join(BOPOS_DIR, "state", "uid")) as source:
            token = source.read().strip()
            if token:
                return token
    except OSError:
        pass
    if len(argv) > 1 and argv[1] and argv[1] != "unknown":
        return str(argv[1])
    return discover_primary_mac() or str(uuid.uuid4())


def resolve_id(uid, path=None, store=None):
    # boot resolution order (contract section 5):
    # persisted assignment -> bopos.devices seed -> unassigned
    if store is not None:
        assignment = store.get("assignment")
        if assignment:
            try:
                return int(float(assignment[0]))
            except (TypeError, ValueError):
                pass
    if path is None:
        path = os.path.join(BOPOS_DIR, "bopos.devices")
    try:
        with open(path) as source:
            for row in reader(source, skipinitialspace=True):
                if len(row) >= 3 and row[0].strip() == uid:
                    try:
                        return int(float(row[2].strip()))
                    except ValueError:
                        return -1
    except OSError:
        pass
    return -1


def resolve_elements(store):
    # element positions ride the persisted assignment (contract sec 5):
    # [id, name, x1, y1, x2, y2, ...] -- pair order is the element index
    assignment = store.get("assignment") or []
    values = []
    for value in assignment[2:]:
        try:
            values.append(float(value))
        except (TypeError, ValueError):
            return []
    return [[values[i], values[i + 1]] for i in range(0, len(values) - 1, 2)]


def resolve_version():
    try:
        result = subprocess.run(["git", "-C", BOPOS_DIR, "rev-parse", "--short", "HEAD"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0:
            version = result.stdout.decode(errors="replace").strip()
            if version:
                return version
    except Exception:
        pass
    return "unknown"


def provision_report():
    """Installed vs required provision level, or None when either can't be read.

    The installed level is the root-owned marker `bopos update` writes; the
    required one is this checkout's own requirement. Installed below required
    means new Python is running against older root-owned pieces (contract 1.27).
    """
    try:
        return {
            "installed": provision_level.read_level(provision_level.MARKER),
            "required": provision_level.read_level(
                os.path.join(BOPOS_DIR, provision_level.REQUIREMENT)),
        }
    except (OSError, ValueError):
        return None


class NodeState:
    def __init__(self, argv=None):
        self.config = read_node_config()
        self.performance_path = os.path.join(BOPOS_DIR, "state", "performance.json")
        self.performance = performance_mode.load(self.performance_path)
        self.update_model = ("ephemeral" if self.config.get("UPDATE_MODEL") == "ephemeral"
                             else "persistent")
        self.store = Store(os.path.join(BOPOS_DIR, "state", "store"),
                           persistent=(self.update_model == "persistent"))
        self.uid = resolve_uid(argv)
        self.id = resolve_id(self.uid, store=self.store)
        self.version = resolve_version()
        # People-facing display version, resolved once like the hash above;
        # it rides /os/report only (contract 1.26), never /hb or /os/rev.
        self.release = version_identity.display_version(BOPOS_DIR)
        self.mixer_control = None
        stored_enabled = self.store.get("device_enabled")
        if stored_enabled and stored_enabled[0] in (0, 1, False, True):
            self.device_enabled = bool(stored_enabled[0])
        else:
            legacy_muted = self.store.get("device_muted")
            self.device_enabled = not bool(
                legacy_muted and legacy_muted[0] in (1, True))
            if self.store.put("device_enabled", [int(self.device_enabled)]):
                self.store.delete("device_muted")
        self.mute_all = False
        # The last master this node heard, kept across reboots so a box set up
        # over the network boots without one at that level (contract sec 4.1).
        # None until the first master arrives: the engine keeps its own 1.0.
        self.master = master_term.stored(self.store)
        self.master_stored = self.master
        self.master_changed_at = 0.0
        self.master_flush = None
        self.elements = resolve_elements(self.store)
        self.groups = group_protocol.stored_group_ids(self.store.get("groups"))
        self.points = {}  # current /pt field: id -> (x, y, r, f); silence = hold
        self.reports = {}
        self.reports_lock = threading.Lock()
        self.audio_status = "active"
        self.audio_error = None


node_state = NodeState()

# The log facility resolves its destination per entry from the live node
# config, so a `usb` choice follows a hot-inserted stick and falls back to
# internal when it is absent -- no restart, no dropped entries (contract
# sec 4.2 /log; see python/log_config.py).
nodelog.configure(lambda: node_log_directory(node_state))


def development_allowed(operation, state=None):
    """Device-side gate shared by development operations and IO writes."""
    state = state or node_state
    return performance_mode.allows(getattr(state, "performance", False), operation)


def node_log_directory(state):
    if getattr(state, "performance", False):
        return performance_mode.ram_directory(BOPOS_DIR)
    return log_config.effective_dir(state.config)


def set_performance(value, reply_socket, requester, state=None):
    state = state or node_state
    if type(value) not in (int, float) or value not in (0, 1):
        return False
    with admin_lock:
        active = bool(value)
        if active != getattr(state, "performance", False):
            def update():
                performance_mode.save(state.performance_path, active)
                state.performance = active
            try:
                # Flush the old destination before entering Performance.
                # Serialize the mode change with bridge sends. Requests
                # already sent may finish; queued writes are refused now.
                control = node_io(state)
                stream = node_stream(state)
                with control.lock, stream.lock:
                    nodelog.change_destination(update)
                    control.recheck_writes()
                    if active:
                        stream.close()
            except OSError as error:
                print("WARNING: could not persist Performance:", error)
                return report_reply(reply_socket, requester, state)
        # The report confirms both a change and an idempotent fleet assertion.
        return report_reply(reply_socket, requester, state)


def expected_engine_name():
    patch_path = active_patch_path()
    if patch_path:
        patch_manifest, _error = manifest.load(patch_path)
        if patch_manifest is not None:
            return os.path.basename(patch_manifest["engine"])
    return "pd"


def engine_alive():
    return engine_service.alive(expected_engine_name(), PROC_DIR)


def read_rssi(state=None):
    state = state or node_state
    if state.config.get("HB_RSSI") == "0" or sys_wireless is None:
        return None
    try:
        rssi, _quality = sys_wireless.read_wireless()
        return rssi
    except Exception:
        return None


def build_heartbeat(state=None):
    state = state or node_state
    msg = OSCMessage("/hb")
    msg.append(str(state.uid), 's')
    msg.append(int(state.id), 'i')
    msg.append(str(state.version), 's')
    msg.append(int(engine_alive()), 'i')
    rssi = read_rssi(state)
    if rssi is not None:
        msg.append(int(rssi), 'i')
    return msg


hb_wake = threading.Event()  # set() to force an immediate beat (assign ack)

fetch_queue = queue.Queue()
fetch_jobs = {}
fetch_lock = threading.Lock()
fetch_worker = None
fetch_active_key = None


def _fetched_reply(reply_socket, requester, slot, status):
    msg = OSCMessage("/os/fetched")
    msg.append(str(slot), 's')
    msg.append(str(status), 's')
    try:
        reply_socket.sendto(msg.getBinary(), (requester, 5550))
    except Exception as error:
        print("WARNING: fetch reply failed:", error)


def _fetch_progress_reply(reply_socket, requester, slot, status):
    """Report only progress states the node can observe honestly."""
    msg = OSCMessage("/os/fetch-progress")
    msg.append(str(slot), 's')
    msg.append(str(status), 's')
    try:
        reply_socket.sendto(msg.getBinary(), (requester, 5550))
    except Exception as error:
        print("WARNING: fetch progress reply failed:", error)


def _execute_fetch(uri, slot, state=None):
    # A queued patch fetch rechecks the gate at execution, under the same lock
    # as mode changes. An in-flight mutation finishes before Performance is
    # acknowledged; nothing queued can start afterwards.
    with admin_lock:
        if slot.startswith("patch:") and not development_allowed("patch-fetch", state):
            return False, "performance"
        active_name = None
        if slot.startswith("patch:"):
            active_path = active_patch_path()
            active_name = os.path.basename(active_path) if active_path else None
        restart_engine = (slot.startswith("patch:")
                          and active_name == slot[len("patch:"):])
        stopped = False
        if restart_engine:
            stopped = run_command(
                engine_service.command("stop")) == 0
        try:
            if restart_engine and not stopped:
                ok, detail = False, "failed to stop active patch engine"
            else:
                ok, detail = fetcher.fetch(uri, slot,
                                           os.path.join(BOPOS_DIR, "assets"),
                                           os.path.join(BOPOS_DIR, "patches"))
        except Exception as error:
            ok, detail = False, str(error)
        finally:
            if stopped:
                start_status = start_engine()
                if start_status != 0 or engine_alive() != 1:
                    ok = False
                    detail = "{}; failed to restart active patch engine".format(detail)
        return ok, detail


def _fetch_worker_loop():
    global fetch_active_key
    while True:
        key = fetch_queue.get()
        uri, slot = key
        with fetch_lock:
            fetch_active_key = key
            requesters = list(fetch_jobs.get(key, []))
        for reply_socket, requester in requesters:
            _fetch_progress_reply(reply_socket, requester, slot, "fetching")
        ok, detail = _execute_fetch(uri, slot)
        with fetch_lock:
            requesters = fetch_jobs.pop(key, [])
            fetch_active_key = None
        print("FETCH {} {}: {} ({})".format(uri, slot, "ok" if ok else "err", detail))
        for reply_socket, requester in requesters:
            _fetched_reply(reply_socket, requester, slot, "ok" if ok else "err")
        fetch_queue.task_done()


def queue_fetch(uri, slot, requester, reply_socket):
    global fetch_worker
    key = (uri, slot)
    with fetch_lock:
        if key in fetch_jobs:
            fetch_jobs[key].append((reply_socket, requester))
            status = "fetching" if fetch_active_key == key else "queued"
        else:
            fetch_jobs[key] = [(reply_socket, requester)]
            fetch_queue.put(key)
            status = "queued"
        # Emit queued before a newly started worker can emit fetching, and hold
        # the lock so a completion cannot overtake a coalesced requester's state.
        _fetch_progress_reply(reply_socket, requester, slot, status)
        if fetch_worker is None or not fetch_worker.is_alive():
            fetch_worker = threading.Thread(target=_fetch_worker_loop, daemon=True)
            fetch_worker.start()


def start_engine(action="start", no_block=False):
    """Start (or restart) the engine unit with the latest master stored first.

    The launcher reads the stored master into the engine's run context, so a
    master still waiting out its store delay is written now. The heartbeat is
    woken so the new engine instance gets its context promptly.
    """
    flush_master()
    status = run_command(engine_service.command(action, no_block=no_block))
    hb_wake.set()
    return status


# While a running engine hasn't taken its context yet, try again this soon
# rather than a whole heartbeat interval later.
CONTEXT_RETRY_SECONDS = 1.0
UNKNOWN_ENGINE_INSTANCE = ("unknown",)


def engine_context_tick(state, delivered):
    """One heartbeat's look at the engine: redeliver context to a new instance.

    `delivered` is the engine instance that last took its context, or None.
    An engine restarted between two beats is a new instance even though both
    beats saw it alive, so it is compared by instance, not by a sampled 0.
    Returns (the instance now delivered, or None; the wait before the next look).
    """
    if engine_alive() != 1:
        return None, None
    # An unreadable instance can't be compared: deliver once, as before,
    # until the engine is next seen down.
    instance = engine_service.instance() or UNKNOWN_ENGINE_INSTANCE
    if delivered is not None and (instance == delivered
                                  or instance is UNKNOWN_ENGINE_INSTANCE):
        return delivered, None
    # engine_alive() can lead PD actually binding its port, so a refusal is
    # retried soon -- never let it escape this loop (that killed the heartbeat
    # thread on a cold boot).
    if deliver_engine_context(state):
        return instance, None
    return None, CONTEXT_RETRY_SECONDS


def heartbeat_loop(state=None):
    state = state or node_state
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    delivered = None
    next_beat = 0.0
    while True:
        delivered, retry = engine_context_tick(state, delivered)
        now = monotonic()
        interval = 2.0 if state.id == -1 else 10.0
        # A context retry looks again soon, but the heartbeat keeps its own
        # pace unless something woke the loop on purpose.
        if now >= next_beat or hb_wake.is_set():
            hb_wake.clear()
            try:
                sock.sendto(build_heartbeat(state).getBinary(),
                            (state.config.get("HB_TARGET") or "255.255.255.255", 5550))
            except Exception as error:
                print("WARNING: heartbeat send failed:", error)
            next_beat = now + interval
        wait = max(0.0, next_beat - monotonic())
        hb_wake.wait(min(wait, retry) if retry else wait)


def selector_matches(selector, device_id, memberships=()):
    return group_protocol.selector_matches(selector, device_id, memberships)


def run_command(argv):
    try:
        return subprocess.run(argv).returncode
    except Exception:
        return -1


# ALSA playback-switch control names we know how to toggle, DAC-specific first.
# DigiAMP+/pcm512x DACs expose "Digital"; generic/onboard cards use the rest.
KNOWN_MIXER_CONTROLS = ("Digital", "Master", "PCM", "Speaker", "Headphone", "Analogue")


def _alsa_card_ids():
    """ALSA card id strings in index order, e.g. ['vc4hdmi', 'DigiAMP']."""
    ids = []
    try:
        with open("/proc/asound/cards") as source:
            for line in source:
                match = re.match(r"\s*\d+\s+\[(\S+)\s*\]", line)
                if match:
                    ids.append(match.group(1))
    except OSError:
        pass
    return ids


def _is_hdmi_card(card_id):
    lowered = card_id.lower()
    return "hdmi" in lowered or "vc4" in lowered


def mute_targets(state=None):
    """(card, control) pairs to try for amixer mute, best first.

    A configured SOUNDCARD/MIXER_CONTROL wins; otherwise the DAC is auto-detected
    by skipping HDMI cards (a fresh Pi's default card is the HDMI device, not the
    DAC -- the root of the mute bug). `card` is an ALSA id passed to `amixer -c`;
    None means the default card.
    """
    state = state or node_state
    configured_card = state.config.get("SOUNDCARD") or None
    configured_control = state.config.get("MIXER_CONTROL") or None
    targets = []

    def add(card, control):
        pair = (card, control)
        if control and pair not in targets:
            targets.append(pair)

    # A previously-successful pair is retried first.
    if isinstance(state.mixer_control, tuple):
        add(*state.mixer_control)
    # Explicit configuration (from bopos.config).
    if configured_card or configured_control:
        add(configured_card, configured_control)
        for name in KNOWN_MIXER_CONTROLS:
            add(configured_card, name)
    # Auto-detect: every non-HDMI card, DAC-specific control names first.
    for card_id in _alsa_card_ids():
        if not _is_hdmi_card(card_id):
            for name in KNOWN_MIXER_CONTROLS:
                add(card_id, name)
    # Last resort: the default card with generic names.
    for name in KNOWN_MIXER_CONTROLS:
        add(None, name)
    return targets


def enforce_mute(value, state=None):
    """Mute/unmute via the sound card's mixer, targeting the DAC exactly.

    If no working mixer control is found the mute simply fails -- we never stop
    the engine as a fallback (Bob, 2026-07-23: node-bug fix). A mute must never
    kill audio playback; a node can be shut down if hard silence is required.
    """
    state = state or node_state
    action = "mute" if int(value) == 1 else "unmute"
    for card, control in mute_targets(state):
        argv = ["amixer", "-q"]
        if card:
            argv += ["-c", card]
        argv += ["sset", control, action]
        if run_command(argv) == 0:
            state.mixer_control = (card, control)
            return True
    return False


def output_enabled(state=None):
    state = state or node_state
    return bool(getattr(state, "device_enabled", True)
                and not getattr(state, "mute_all", False))


def set_mute(value, state=None):
    """Apply execution MUTE ALL without changing persistent Device enabled."""
    state = state or node_state
    requested_mute = int(value) == 1
    requested_output = bool(getattr(state, "device_enabled", True)) and not requested_mute
    if not enforce_mute(not requested_output, state):
        return False
    state.mute_all = requested_mute
    return True


def set_device_enabled(value, reply_socket, requester, state=None):
    """Persist and acknowledge one exact physical Device enabled state."""
    state = state or node_state
    value = node_protocol.switch(value)
    if value is None:
        return False
    requested_output = bool(value) and not getattr(state, "mute_all", False)
    if not enforce_mute(not requested_output, state):
        return False
    # Publish/persist only an applied mixer operation, never a failed intent.
    # If persistence fails, the live report must still reflect what was applied;
    # the old durable setting remains and no success receipt is sent.
    state.device_enabled = bool(value)
    if not state.store.put("device_enabled", [value]):
        return False
    send_protocol_reply(reply_socket, requester,
                        node_protocol.enabled(state.uid, value, output_enabled(state)))
    return True


def flash_led():
    def flash():
        for name in ("ACT", "led0"):
            directory = os.path.join(LED_SYS, name)
            if not os.path.isdir(directory):
                continue
            trigger_path = os.path.join(directory, "trigger")
            brightness_path = os.path.join(directory, "brightness")
            trigger = None
            try:
                with open(trigger_path) as source:
                    match = re.search(r"\[([^]]+)\]", source.read())
                    trigger = match.group(1) if match else None
                with open(trigger_path, "w") as target:
                    target.write("none")
            except Exception:
                pass
            for index in range(6):
                try:
                    with open(brightness_path, "w") as target:
                        target.write(str(index % 2))
                except Exception:
                    pass
                sleep(0.25)
            if trigger:
                try:
                    with open(trigger_path, "w") as target:
                        target.write(trigger)
                except Exception:
                    pass
            return
    threading.Thread(target=flash, daemon=True).start()


def identify(uid=None, state=None):
    state = state or node_state
    if uid is not None and str(uid) != state.uid:
        return False
    notify_engine("identify")
    flash_led()
    print("IDENTIFY:", state.uid, "id", state.id)
    return True


def set_device_hostname(hostname, reply_socket, requester, state=None):
    """Apply one validated exact-UID hostname and return a terminal receipt."""
    state = state or node_state
    hostname = str(hostname)
    if HOSTNAME_RE.fullmatch(hostname) is None:
        return False
    status = "ok"
    if socket.gethostname() != hostname:
        try:
            completed = subprocess.run(
                ["sudo", "-n", HOSTNAME_HELPER, hostname],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=20, check=False)
            status = "ok" if completed.returncode == 0 else "err"
        except (OSError, subprocess.TimeoutExpired):
            status = "err"
    send_protocol_reply(reply_socket, requester,
                        node_protocol.hostname(state.uid, hostname, status))
    if status == "ok":
        hb_wake.set()
    return True


def send_groups_to_engine(state=None):
    """Push the node's current Seat-group membership to the live engine.

    Engine group-context amendment (2026-07-20): a full, sentinel-shaped
    list on every successful membership change, mirroring the launch
    delivery in runcontext.py and bash/run/engine.sh. Callers only invoke this
    after durably committing the new membership, so a rejected or
    failed-to-persist change never reaches here.
    """
    state = state or node_state
    msg = OSCMessage("/groups")
    for group_id in group_protocol.wire_groups(state.groups):
        msg.append(group_id, 'i')
    send_to_engine(msg)


# --- engine-ready replay boundary -------------------------------------------
# Durable authoritative state the node owns and must (re)deliver once the engine
# opens its port: the Seat id, Seat-group memberships, and the latest *static*
# value of each live parameter. Transient traffic (events, points) and running
# automation generators (fade/loop/lfo -- forgotten by design across restarts,
# per the parameter-automation ratification) are never buffered or replayed.
param_replay_lock = threading.Lock()
latest_static_params = {}  # canonical param identity -> (ParamSpec, declaration)


def record_static_param(identity_str, spec, declaration):
    """Remember the latest static ('set') value of a param for engine-ready replay."""
    if getattr(spec, "kind", None) != "set":
        # A non-static spec supersedes any stored static value: once a param is
        # being driven by a generator (or explicitly stopped), a stale 'set'
        # must not be replayed over it.
        with param_replay_lock:
            latest_static_params.pop(identity_str, None)
        return
    with param_replay_lock:
        latest_static_params[identity_str] = (spec, declaration)


MASTER_STORE_SECONDS = 1.0
master_lock = threading.RLock()
master_write_lock = threading.Lock()


def hold_master(args, state=None):
    """Remember the latest master; store it once it has been still a moment.

    A fader drag or a fade sends many masters a second. Only a value that has
    stood for MASTER_STORE_SECONDS reaches the SD card, and a repeat of the
    stored value writes nothing. A finite value outside 0..1 is held clipped,
    as the engine plays it.
    """
    state = state or node_state
    value = master_term.value(args[0], clamp=True) if args else None
    if value is None:
        return False
    with master_lock:
        state.master = value
        state.master_changed_at = monotonic()
        if getattr(state, "master_flush", None) is None:
            _arm_master_flush(state, MASTER_STORE_SECONDS)
    return True


def _arm_master_flush(state, delay):
    timer = threading.Timer(delay, _settle_master, (state,))
    timer.daemon = True
    # Start before publishing: a reader of master_flush must never see an
    # unstarted timer (join() would raise). The caller holds master_lock,
    # which the callback needs, so the new timer can't run before this.
    timer.start()
    state.master_flush = timer


def _settle_master(state):
    with master_lock:
        if getattr(state, "master_flush", None) is not threading.current_thread():
            return  # a flush or a newer timer has taken over
        quiet = monotonic() - getattr(state, "master_changed_at", 0.0)
        if quiet < MASTER_STORE_SECONDS:
            _arm_master_flush(state, MASTER_STORE_SECONDS - quiet)
            return
        state.master_flush = None
    flush_master(state)


def flush_master(state=None):
    """Store the held master now if it differs from the stored one.

    Called when it has settled, and before anything that restarts the engine
    or stops the node, so a launch or the next boot reads the latest value.
    The SD write happens outside master_lock, so the LAN thread never waits
    on it.
    """
    state = state or node_state
    with master_write_lock:
        with master_lock:
            timer = getattr(state, "master_flush", None)
            if timer is not None and timer is not threading.current_thread():
                timer.cancel()
            state.master_flush = None
            value = getattr(state, "master", None)
            if value is None or value == getattr(state, "master_stored", None):
                return True
        if not state.store.put(master_term.STORE_KEY, [value]):
            return False
        with master_lock:
            state.master_stored = value
        return True


def send_master_to_engine(state=None):
    """Give a starting engine the held master; with none held, send nothing."""
    state = state or node_state
    with master_lock:
        value = getattr(state, "master", None)
        if value is None:
            return True
        msg = OSCMessage("/os/master")
        msg.append(float(value), 'f')
        # Under the lock, so a master relayed meanwhile can't be overtaken.
        return send_to_engine(msg)


def deliver_engine_context(state=None):
    """Redeliver id, groups, master and latest static params to a ready engine.

    Idempotent full-state: harmless on the normal launch path (the engine also
    pulls /id via /config and gets launch-time run context), essential when the
    Dashboard mutated assignment/groups/params during the window the engine port
    was closed and those sends were dropped.
    """
    state = state or node_state
    msg = OSCMessage("/id")
    msg.append(state.id, 'i')
    # engine_alive() goes true on the unit cgroup, which can be a beat before Pure Data
    # actually binds its OSC port -- so this first send may still be refused.
    # Report that so heartbeat_loop retries rather than dropping the redelivery.
    if not send_to_engine(msg):
        return False
    if not create_manifest_modules(state):
        return False
    send_groups_to_engine(state)
    send_master_to_engine(state)
    with param_replay_lock:
        pending = list(latest_static_params.items())
    for identity_str, (spec, declaration) in pending:
        try:
            param_generator.apply(identity_str, spec, declaration)
        except Exception as error:
            print("WARNING: param replay failed for", identity_str, ":", error)
    return True


def typed_append(msg, value):
    if isinstance(value, bool):
        msg.append(int(value), 'i')
    elif isinstance(value, int):
        msg.append(value, 'i')
    elif isinstance(value, float):
        msg.append(value, 'f')
    else:
        msg.append(str(value), 's')


def apply_assign(args, state=None):
    # /all/os/assign <uid> <id> <name> [posx posy pos2x pos2y]
    # idempotent full-state; only the node whose uid matches applies it
    state = state or node_state
    parsed = node_protocol.assignment(args)
    if parsed is None or parsed[0] != state.uid:
        return False
    _uid, new_id, name, elements = parsed
    positions = [coordinate for element in elements for coordinate in element]
    changing_seat = new_id != state.id
    if changing_seat:
        # Omission is the safe intermediate state: old groups must be durable
        # before the new Seat can become routable.
        if not state.store.put("groups", []):
            return False
        state.groups = ()
        send_groups_to_engine(state)
    if not state.store.put("assignment", [new_id, name] + positions):
        return False
    state.id = new_id
    msg = OSCMessage("/id")
    msg.append(new_id, 'i')
    send_to_engine(msg)
    state.elements = [[positions[i], positions[i + 1]]
                      for i in range(0, len(positions) - 1, 2)]
    hb_wake.set()
    print(f"ASSIGNED: id {new_id} name {name}" + (f" pos {positions}" if positions else ""))
    return True


def apply_unassign(state=None):
    """Clear the node-side assignment replica without changing its hostname."""
    state = state or node_state
    # Persist an explicit -1 tombstone rather than deleting the key: otherwise
    # boot resolution would fall through to bopos.devices and resurrect a
    # revoked seed assignment.
    assignment = state.store.get("assignment") or []
    name = str(assignment[1]) if len(assignment) > 1 else socket.gethostname()
    if not state.store.put("groups", []):
        return False
    state.groups = ()
    send_groups_to_engine(state)
    if not state.store.put("assignment", [-1, name]):
        return False
    state.id = -1
    state.elements = []
    msg = OSCMessage("/id")
    msg.append(-1, 'i')
    send_to_engine(msg)
    hb_wake.set()
    print(f"UNASSIGNED: {state.uid}")
    return True


def apply_groups(args, reply_socket, requester, state=None):
    """Apply one UID-attributable, validated full membership replacement."""
    state = state or node_state
    if not args or not isinstance(args[0], str) or args[0] != state.uid:
        return False
    memberships = group_protocol.group_ids(args[1:])
    if memberships is None or not state.store.put("groups", memberships):
        return False
    state.groups = memberships
    send_groups_to_engine(state)
    send_protocol_reply(reply_socket, requester,
                        node_protocol.memberships(state.uid, memberships))
    return True


def apply_points(parts, args, state=None):
    # /pt plane (contract sec 4.1): selector-less broadcast geometry. Helper
    # owns the proximity math; the engine sees only shaped
    # scalars as /pt <pointId> <element> <v> on 6661 (element 0-based, pair
    # order from the assignment). A removed point releases with one v=0.
    state = state or node_state
    parsed = pointfield.parse_wire(parts, args)
    if parsed is None:
        return False
    kind, payload = parsed
    if kind == "frame":
        removed = set(state.points) - set(payload)
        state.points = payload
        changed = payload
    elif kind == "set":
        point_id, point = payload
        state.points[point_id] = point
        removed = set()
        changed = {point_id: point}
    else:  # clear
        removed = {payload} if payload in state.points else set()
        state.points.pop(payload, None)
        changed = {}
    if not state.elements:
        return True
    entries = pointfield.decompose(changed, state.elements)
    for point_id in sorted(removed):
        for index in range(len(state.elements)):
            entries.append((point_id, index, 0.0))
    for point_id, element, value in entries:
        msg = OSCMessage("/pt")
        msg.append(int(point_id), 'i')
        msg.append(int(element), 'i')
        msg.append(float(value), 'f')
        send_to_engine(msg)
    return True


def relay_provided_term(address, args):
    """Deliver a selector-stripped full-state value to a non-PD engine."""
    msg = OSCMessage(address)
    for value in args:
        typed_append(msg, value)
    send_to_engine(msg)
    # The LAN dispatcher reports whether the term was handled, even while the
    # engine is down. Delivery/replay callers check send_to_engine themselves.
    return True


admin_lock = threading.Lock()


def rev_reply(reply_socket, requester, state=None, status=None, phase=None):
    # /os/rev <sha> <model> <uid> -- attributable convergence (v1.5, sec 7).
    state = state or node_state
    state.version = resolve_version()
    try:
        send_protocol_reply(reply_socket, requester, node_protocol.revision(
            state.version, state.update_model, state.uid, status, phase))
    except Exception as error:
        print("WARNING: rev reply failed:", error)


def installed_patches():
    """Return the stable, declared patch-listing shape from contract section 7."""
    patches_dir = os.path.join(BOPOS_DIR, "patches")
    active_path = active_patch_path()
    active_name = os.path.basename(active_path) if active_path else None
    result = []
    try:
        names = sorted(os.listdir(patches_dir))
    except OSError:
        names = []
    for name in names:
        # Installed names may include dots; hidden/control entries are framework-owned.
        if name.startswith("."):
            continue
        patch_path = os.path.join(patches_dir, name)
        if not os.path.isdir(patch_path):
            continue
        patch_manifest, _error = manifest.load(patch_path)
        entry = node_protocol.patch_row(name, name == active_name, patch_manifest is not None)
        try:
            # same walker as the host catalog (contract sec 7, v1.4); the
            # stat-signature cache keeps repeat listings cheap on a Zero
            entry["fingerprint"] = identity.fingerprint(patch_path)
        except OSError:
            pass  # unreadable content: honest listing without an identity
        result.append(entry)
    if result:
        try:
            # a listing just paid for the hashes; persist them so the next
            # engine launch resolves its run-context patch-fingerprint
            identity.save_hash_cache(patches_dir)
        except OSError as error:
            print("WARNING: patch fingerprint cache save failed:", error)
    return result


class FingerprintCacheWarmer:
    """One low-priority background warm at a time for one inventory kind."""

    def __init__(self, kind):
        self.kind = kind
        self.lock = threading.Lock()
        self.thread = None

    def _run(self, root):
        try:
            # On Linux nice is per-thread. Warming remains off the OSC thread
            # even on platforms that reject this priority adjustment.
            try:
                os.nice(10)
            except OSError:
                pass
            identity.warm_hash_cache(root)
        except OSError as error:
            print("WARNING: {} fingerprint warm failed:".format(self.kind), error)

    def warm(self, root):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return self.thread
            self.thread = threading.Thread(target=self._run, args=(root,), daemon=True)
            self.thread.start()
            return self.thread

    def initialise(self, root):
        try:
            identity.load_hash_cache(root)
        except OSError as error:
            print("WARNING: {} fingerprint cache load failed:".format(self.kind), error)
        return self.warm(root)


_asset_cache_warmer = FingerprintCacheWarmer("asset")
_patch_cache_warmer = FingerprintCacheWarmer("patch")


def warm_asset_cache(assets_root=None):
    return _asset_cache_warmer.warm(assets_root or ASSETS_ROOT)


def initialise_asset_cache(assets_root=None):
    return _asset_cache_warmer.initialise(assets_root or ASSETS_ROOT)


def warm_patch_cache(patches_dir=None):
    # Persists patches/.hashcache.json for launch-time patch-fingerprint.
    return _patch_cache_warmer.warm(patches_dir or os.path.join(BOPOS_DIR, "patches"))


def initialise_patch_cache(patches_dir=None):
    return _patch_cache_warmer.initialise(patches_dir or os.path.join(BOPOS_DIR, "patches"))


def installed_assets(assets_root=None):
    """Return installed slots without ever hashing on the reply path."""
    assets_root = assets_root or ASSETS_ROOT
    result = []
    needs_warm = False
    for name in asset_slots.installed_names(assets_root):
        path = os.path.join(assets_root, name)
        try:
            info = identity.cached_directory_info(path)
        except OSError:
            info = {"fingerprint": None, "files": 0, "bytes": 0}
        entry = {"name": name, "fingerprint": info["fingerprint"],
                 "files": info["files"], "bytes": info["bytes"]}
        needs_warm = needs_warm or entry["fingerprint"] is None
        result.append(entry)
    if needs_warm:
        warm_asset_cache(assets_root)
    return result


def run_admin_verb(callback, args, state, reply_socket=None, requester=None):
    # serialized so two provisioning verbs can't interleave in one git tree
    with admin_lock:
        operation = next((name for name, handler in PROVISION_VERBS.items()
                          if handler is callback), None)
        if operation and not development_allowed(operation, state):
            if reply_socket is not None:
                rev_reply(reply_socket, requester, state, "err", "performance")
            return
        outcome = None
        try:
            outcome = callback('', '', [str(value) for value in args], '')
        except Exception as error:
            print("WARNING: admin verb failed:", error)
            outcome = {"status": "err", "phase": "exception"}
        if reply_socket is not None:
            # after convergence, so the sha is the post-action one
            if isinstance(outcome, dict):
                rev_reply(reply_socket, requester, state,
                          outcome.get("status", "err"), outcome.get("phase", "unknown"))
            else:
                rev_reply(reply_socket, requester, state)
        if (isinstance(outcome, dict) and outcome.get("status") == "ok"
                and outcome.get("reboot")):
            if not request_power_action("reboot") and reply_socket is not None:
                rev_reply(reply_socket, requester, state, "err", "reboot")


def audio_report(state=None):
    state = state or node_state
    return {
        "configured": audio_config.from_node_config(state.config),
        "active": audio_config.read_active(
            os.path.join(BOPOS_DIR, "run", "audio-config.json")),
        "cards": audio_config.discover_cards(),
        "status": getattr(state, "audio_status", "active"),
        "error": getattr(state, "audio_error", None),
    }


def log_report(state=None):
    state = state or node_state
    report = log_config.status_object(state.config)
    if getattr(state, "performance", False):
        report["effective"] = "ram"
    return report


def log_config_reply(reply_socket, requester, status, state=None):
    # /os/log-config <uid> <ok|err> <json> -- the json is the complete log
    # state object (configured/effective/usb_present). Mirrors audio-config,
    # minus the phase arg: applying a destination is atomic and needs no
    # transactional restart/rollback.
    state = state or node_state
    send_protocol_reply(reply_socket, requester,
        node_protocol.json_reply('/os/log-config', log_report(state), state.uid, status))


def apply_log_config(payload, reply_socket, requester, state=None):
    """Persist one bounded log destination (internal|usb). No engine restart:
    logging is independent of audio; the destination hook picks up the new
    config on the next entry."""
    state = state or node_state
    try:
        candidate = log_config.validate(json.loads(str(payload)))
    except (ValueError, TypeError):
        log_config_reply(reply_socket, requester, "err", state)
        return False
    config_path = os.path.join(BOPOS_DIR, "bopos.config")
    try:
        log_config.update_config_file(config_path, candidate["destination"])
        state.config = read_node_config(config_path)
    except (OSError, ValueError):
        log_config_reply(reply_socket, requester, "err", state)
        return False
    log_config_reply(reply_socket, requester, "ok", state)
    return True


def apply_wifi_config(payload, reply_socket, requester, state=None):
    # Do not log request arguments or helper stderr: either can contain PSKs.
    state = state or node_state

    def receipt(status, phase, observed):
        send_protocol_reply(reply_socket, requester,
            node_protocol.json_reply('/os/wifi-config', observed, state.uid, status, phase))

    with admin_lock:
        if not development_allowed("wifi-config", state):
            status, phase, observed = "err", "performance", wifi_config.helper_status()
            receipt(status, phase, observed)
        else:
            status, phase, observed = wifi_config.apply(payload, receipt=receipt)
        if status == "ok":
            # The applied receipt went out before the helper activated, and says
            # what was asked for. Now that the helper has exited, tell the host
            # what the node actually has (contract 1.27). Still under the lock,
            # so a second push can't start activating while this reads status.
            # A push that moved the link can leave no route to the host; the
            # send then fails and the host asks again on its own terms.
            try:
                report_reply(reply_socket, requester, state)
            except OSError as failure:
                print("Wi-Fi outcome report dropped:", failure)
    return status == "ok"


def audio_config_reply(reply_socket, requester, status, phase, state=None):
    state = state or node_state
    send_protocol_reply(reply_socket, requester,
        node_protocol.json_reply('/os/audio-config', audio_report(state), state.uid, status, phase))


def _restart_audio_engine():
    if run_command(engine_service.command("stop")) != 0:
        return False
    return start_engine() == 0


def _restore_config(path, existed, content, mode):
    if existed:
        audio_config.atomic_write(path, content, mode)
    else:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def apply_audio_config(payload, reply_socket, requester, state=None):
    """Apply one complete audio configuration and recover the prior engine."""
    state = state or node_state
    # Audio restart must not interleave with patch switching, framework
    # convergence, or another lifecycle action.
    with admin_lock:
        try:
            candidate = json.loads(str(payload))
            candidate = audio_config.validate(
                candidate, audio_config.discover_cards())
        except (ValueError, TypeError) as error:
            state.audio_status = "error"
            state.audio_error = str(error)
            audio_config_reply(reply_socket, requester, "err", "invalid", state)
            return False

        config_path = os.path.join(BOPOS_DIR, "bopos.config")
        try:
            with open(config_path, "rb") as source:
                previous_content = source.read()
            previous_mode = os.stat(config_path).st_mode & 0o777
            existed = True
        except FileNotFoundError:
            previous_content, previous_mode, existed = b"", 0o644, False
        previous_config = dict(state.config)
        state.audio_status = "applying"
        state.audio_error = None

        failure = None
        try:
            audio_config.update_config_file(config_path, candidate)
            if not _restart_audio_engine():
                failure = "JACK did not start with the requested settings."
            else:
                state.config = read_node_config(config_path)
                audio_config.write_active(
                    os.path.join(BOPOS_DIR, "run", "audio-config.json"),
                    candidate)
                # Enabling output is best-effort on cards without a switch;
                # disabling output is a hard safety condition.
                mute_ok = enforce_mute(not output_enabled(state), state)
                if not output_enabled(state) and not mute_ok:
                    failure = "The restarted card could not enforce output safety."
        except (OSError, ValueError) as error:
            failure = "Could not persist or start the requested settings: {}".format(error)

        if failure is None:
            state.audio_status = "active"
            state.audio_error = None
            audio_config_reply(reply_socket, requester, "ok", "applied", state)
            return True

        try:
            _restore_config(config_path, existed, previous_content, previous_mode)
            state.config = previous_config
            recovered = _restart_audio_engine()
            if recovered:
                active = audio_config.from_node_config(previous_config)
                audio_config.write_active(
                    os.path.join(BOPOS_DIR, "run", "audio-config.json"), active)
                enforce_mute(not output_enabled(state), state)
                state.audio_status = "rolled-back"
                state.audio_error = failure
                audio_config_reply(
                    reply_socket, requester, "err", "rolled-back", state)
                return False
        except OSError:
            recovered = False
        state.audio_status = "error"
        state.audio_error = failure + " Recovery of the previous settings failed."
        audio_config_reply(
            reply_socket, requester, "err", "rollback-failed", state)
        return False


def report_reply(reply_socket, requester, state=None):
    state = state or node_state
    patch_path = active_patch_path()
    patch_name = os.path.basename(patch_path) if patch_path else "none"
    patch_manifest = None
    if patch_path:
        patch_manifest, _error = manifest.load(patch_path)
    engine = None
    try:
        with open(os.path.join(BOPOS_DIR, "run", "engine.name")) as source_file:
            engine = source_file.read().strip() or None
    except OSError:
        pass
    if engine is None and patch_manifest is not None:
        engine = patch_manifest["engine"]
    try:
        has_i2c = bool(sys_i2c.have_bus()) if sys_i2c is not None else False
    except Exception:
        has_i2c = False
    try:
        with open(os.path.join(PROC_DIR, "net", "wireless")) as source_file:
            has_wifi = len(source_file.readlines()) > 2
    except OSError:
        has_wifi = False
    try:
        audio_channels = int(state.config.get("AUDIO_CHANNELS"))
    except Exception:
        audio_channels = 2
    try:
        with open(os.path.join(PROC_DIR, "uptime")) as source_file:
            uptime = int(float(source_file.read().split()[0]))
    except Exception:
        uptime = 0
    reply = node_protocol.report(
        uid=state.uid,
        hostname=socket.gethostname(),
        engine=engine or "pd",
        has_i2c=has_i2c,
        has_wifi=has_wifi,
        audio_channels=audio_channels,
        screen=patch_manifest is not None and "screen" in patch_manifest.get("caps", []),
        patch=patch_name,
        uptime=uptime,
        git_rev=state.version,
        release=getattr(state, "release", None),
        provision=provision_report(),
        update_model=state.update_model,
        groups=list(getattr(state, "groups", ())),
        device_enabled=bool(getattr(state, "device_enabled", True)),
        mute_all=bool(getattr(state, "mute_all", False)),
        output_enabled=output_enabled(state),
        performance=bool(getattr(state, "performance", False)),
        audio=audio_report(state),
        log=log_report(state),
        wifi=wifi_config.helper_status(),
        io=node_io(state).snapshot(),
    )
    send_protocol_reply(reply_socket, requester, reply)
    return True


def dispatch_admin_verb(member, args, state, reply_socket, requester):
    if not development_allowed(member, state):
        rev_reply(reply_socket, requester, state, "err", "performance")
        return True
    if member in LIFECYCLE_VERBS:
        # lifecycle cannot reply after executing -- reply first (contract sec 7)
        rev_reply(reply_socket, requester, state)
        threading.Thread(target=run_admin_verb,
                         args=(LIFECYCLE_VERBS[member], args, state),
                         daemon=True).start()
        return True
    if member in PROVISION_VERBS:
        if state.update_model != "persistent":
            # ephemeral: the convergence assertion is an honest no-op (sec 7)
            rev_reply(reply_socket, requester, state)
            return True
        threading.Thread(target=run_admin_verb,
                         args=(PROVISION_VERBS[member], args, state,
                               reply_socket, requester),
                         daemon=True).start()
        return True
    return False


UID_ADMIN_VERBS = node_protocol.UID_ADMIN_VERBS


def node_io(state=None):
    state = state or node_state
    if not hasattr(state, 'io_control'):
        def send_bridge(address, values):
            message = OSCMessage(address)
            for value in values:
                message.append(value)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(message.getBinary(), ('127.0.0.1', 8880))

        def broadcast_error(name, reason):
            message = OSCMessage('/os/io-error')
            for value in (state.uid, name, reason):
                message.append(value, 's')
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(message.getBinary(),
                            (state.config.get('HB_TARGET', '255.255.255.255'), 5550))

        def announce(io):
            message = OSCMessage('/os/io')
            message.append(state.uid, 's')
            message.append(json.dumps(io), 's')
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(message.getBinary(),
                            (state.config.get('HB_TARGET', '255.255.255.255'), 5550))

        state.io_control = io_control.IOControl(
            state.uid, send_bridge, broadcast_error,
            write_allowed=lambda: development_allowed('io-write', state),
            announce=announce)
    return state.io_control


def node_stream(state=None):
    state = state or node_state
    # All entry points create this under the IO control lock, before taking
    # the stream lock. Performance transitions use the same lock order.
    with node_io(state).lock:
        if not hasattr(state, 'io_stream'):
            def send_bridge(address, values):
                message = OSCMessage(address)
                for value in values:
                    message.append(value)
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.sendto(message.getBinary(), ('127.0.0.1', 8880))

            def send_value(packet, target):
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.sendto(packet, target)

            state.io_stream = io_stream.NodeStream(
                state.uid, send_bridge, send_value,
                lambda: development_allowed('io-stream', state))
        return state.io_stream


def io_callback(path, tags, args, source):
    node_io().handle(path, args)


def dispatch_uid_admin(member, args, state, reply_socket, requester):
    """Dispatch the exact UID allowlist and its narrow argument verbs."""
    if member == 'io-stream':
        node_stream(state).request(args, reply_socket, requester)
        return True
    if member == 'io-reinit':
        node_io(state).request('reinit', args[0] if len(args) == 1 else None,
                               reply_socket, requester)
        return True
    if member == 'io-scan' and not args:
        node_io(state).request('scan', None, reply_socket, requester)
        return True
    if member == 'io-write' and len(args) == 1:
        node_io(state).request('write', args[0], reply_socket, requester)
        return True
    if not development_allowed(member, state):
        if member == "wifi-config":
            send_protocol_reply(reply_socket, requester, node_protocol.json_reply(
                '/os/wifi-config', wifi_config.helper_status(), state.uid, 'err', 'performance'))
        return True
    if member == "enabled" and len(args) == 1:
        return set_device_enabled(args[0], reply_socket, requester, state)
    if member == "hostname" and len(args) == 1:
        hostname = str(args[0])
        if HOSTNAME_RE.fullmatch(hostname) is None:
            return False
        threading.Thread(target=set_device_hostname,
                         args=(hostname, reply_socket, requester, state),
                         daemon=True).start()
        return True
    if member == "audio-config" and len(args) == 1:
        threading.Thread(target=apply_audio_config,
                         args=(args[0], reply_socket, requester, state),
                         daemon=True).start()
        return True
    if member == "log-config" and len(args) == 1:
        threading.Thread(target=apply_log_config,
                         args=(args[0], reply_socket, requester, state),
                         daemon=True).start()
        return True
    if member == "wifi-config" and len(args) == 1:
        threading.Thread(target=apply_wifi_config,
                         args=(args[0], reply_socket, requester, state),
                         daemon=True).start()
        return True
    if member not in UID_ADMIN_VERBS or args:
        return False
    if member == "identify":
        return identify(state=state)
    if member == "report":
        return report_reply(reply_socket, requester, state)
    if member == "unassign":
        return apply_unassign(state)
    return dispatch_admin_verb(member, args, state, reply_socket, requester)


# Param-declaration lookup cache: /p/* traffic can arrive at slider-drag
# rates, and a Zero 2 W must not re-read and re-validate the manifest JSON
# per datagram. One stat() per message; reparse only on path/mtime change.
_declared_params = {"path": None, "mtime": None, "params": {}}


def declared_param(identity):
    patch_path = active_patch_path()
    if not patch_path:
        return None
    try:
        mtime = os.stat(os.path.join(patch_path, manifest.MANIFEST_NAME)).st_mtime_ns
    except OSError:
        return None
    if _declared_params["path"] != patch_path or _declared_params["mtime"] != mtime:
        data, _error = manifest.load(patch_path)
        params = {}
        if data is not None:
            for item in manifest.params_of(data):
                params[manifest.qualify_param(item)] = item
        _declared_params.update(path=patch_path, mtime=mtime, params=params)
    return _declared_params["params"].get(identity)


def handle_lan_datagram(datagram, source, reply_socket, state=None):
    state = state or node_state
    try:
        decoded = decodeOSC(datagram)
    except Exception:
        return False
    if len(decoded) < 2:
        return False
    parts = [part for part in str(decoded[0]).split("/") if part]
    args = decoded[2:]
    # Relay provided terms to every engine on the common selector-stripped
    # localhost surface; the address shaping is shared with the audition rig.
    memberships = getattr(state, "groups", ())
    if len(parts) >= 3 and selector_matches(parts[0], state.id, memberships):
        shaped = relay.shape_provided_term(parts, args)
        if shaped is not None:
            address, shaped_args = shaped
            if address.startswith("/p/"):
                declaration = declared_param(address[3:])
                param_identity = address[3:]
                param_type = manifest.param_wire_type(declaration)
                if param_type in ("f", "i"):
                    try:
                        spec = paramgen.parse_message(shaped_args, param_type)
                    except paramgen.ParamGrammarError as error:
                        print(f"WARNING: {address} parameter grammar: {error}")
                        return True
                    record_static_param(param_identity, spec, declaration)
                    return param_generator.apply(param_identity, spec, declaration)
            if address == "/os/master":
                # Hold and relay together, so an engine-start replay can't
                # slip an older value in between.
                with master_lock:
                    hold_master(shaped_args, state)
                    return relay_provided_term(*shaped)
            return relay_provided_term(*shaped)
    # Clock-sync ping omits the selector (always fleet-wide); offset is
    # per-device. Handled before the /os gate below.
    if parts == ["sync", "ping"] and len(args) >= 2:
        # pong unicast to the leader, echoing seq+leaderTime; deviceTime is our
        # own monotonic clock -- never wall clock (NTP steps must not glitch events)
        if not node_protocol.sync_ping(args):
            return False
        send_protocol_reply(reply_socket, source[0],
            node_protocol.sync_pong(state.uid, args, monotonic_ns()))
        return True
    if parts and parts[0] == "pt":
        return apply_points(parts, args, state)
    if (len(parts) >= 3 and parts[1] == "e"
            and selector_matches(parts[0], state.id, memberships)):
        identity_parts = parts[2:]
        event_identity = "/".join(identity_parts)
        if (len(identity_parts) > manifest.MAX_PARAM_SEGMENTS
                or any(manifest.PARAM_NAME.fullmatch(part) is None
                       for part in identity_parts)
                or len(event_identity.encode("ascii")) > manifest.MAX_PARAM_IDENTITY_BYTES
                or not 1 <= len(args) <= manifest.MAX_EVENT_FIELDS + 1
                or not isinstance(args[0], str)
                or decoded[1] != ",s" + "".join(
                    "s" if isinstance(v, str) else "i" if isinstance(v, int) else "f"
                    for v in args[1:])):
            return True
        try:
            elements = manifest.event_values(args[1:])
        except (TypeError, ValueError):
            return True
        shared_time = str(args[0])
        if shared_time == "0":
            fire_event_to_engine(event_identity, elements)
            return True
        try:
            event_scheduler.schedule(int(shared_time), event_identity, elements)
        except (TypeError, ValueError):
            pass
        return True
    if (len(parts) == 3 and parts[1] == "sync" and parts[2] == "offset"
            and args and selector_matches(parts[0], state.id, memberships)):
        try:
            sync_state.push(int(str(args[0])))
        except (TypeError, ValueError):
            pass
        return True
    if parts == ["all", "os", "to"]:
        envelope = node_protocol.uid_envelope(state.uid, args)
        if envelope is None:
            return len(args) >= 2 and args[0] != state.uid
        return dispatch_uid_admin(*envelope, state, reply_socket, source[0])
    if parts == ["all", "os", "groups"]:
        return apply_groups(args, reply_socket, source[0], state)
    if parts == ["all", "os", "performance"]:
        return (len(args) == 1
                and set_performance(args[0], reply_socket, source[0], state))
    if parts == ["all", "os", "assign"]:
        return apply_assign(args, state)
    if (len(parts) != 3 or parts[1] != "os"
            or not selector_matches(parts[0], state.id, memberships)):
        return False
    if parts[2] == "assign":
        # Assignment is an exact literal-all administrative envelope, never a
        # generalized Seat/group-addressed framework verb.
        return False
    if parts[2] == "store" and args:
        return state.store.put(str(args[0]), list(args[1:]))
    if parts[2] == "load" and args:
        msg = OSCMessage("/os/load")
        msg.append(str(args[0]), 's')
        for value in state.store.get(str(args[0])):
            typed_append(msg, value)
        reply_socket.sendto(msg.getBinary(), (source[0], 5550))
        return True
    if parts[2] == "params":
        msg = OSCMessage("/os/params")
        patch_path = active_patch_path()
        text = manifest.raw(patch_path) if patch_path else None
        if text is not None:
            msg.append(text, 's')
        reply_socket.sendto(msg.getBinary(), (source[0], 5550))
        return True
    if parts[2] == "fetch":
        if len(args) < 2:
            _fetched_reply(reply_socket, source[0], "", "err")
            return True
        uri, slot = str(args[0]), str(args[1])
        if slot.startswith("patch:") and not development_allowed("patch-fetch", state):
            _fetched_reply(reply_socket, source[0], slot, "err")
            return True
        asset_slot = identity.valid_asset_slot(slot)
        patch_slot = re.fullmatch(r"patch:[A-Za-z0-9_-]+", slot)
        if not asset_slot and patch_slot is None:
            _fetched_reply(reply_socket, source[0], slot, "err")
            return True
        queue_fetch(uri, slot, source[0], reply_socket)
        return True
    if parts[2] == "patches":
        msg = OSCMessage("/os/patches")
        msg.append(json.dumps(installed_patches(), separators=(",", ":")), 's')
        reply_socket.sendto(msg.getBinary(), (source[0], 5550))
        return True
    if parts[2] == "assets":
        msg = OSCMessage("/os/assets")
        msg.append(json.dumps(installed_assets(), separators=(",", ":")), 's')
        reply_socket.sendto(msg.getBinary(), (source[0], 5550))
        return True
    if parts[2] == "report":
        return report_reply(reply_socket, source[0], state)
    if parts[2] == "ping" and args:
        send_protocol_reply(reply_socket, source[0],
            node_protocol.pong(state.uid, args[0], decoded[1].lstrip(',')[:1]))
        return True
    if parts[2] == "identify":
        identify(args[0] if args else None, state)
        return True
    if parts[2] == "probe" and args:
        if not development_allowed("probe", state):
            return True
        what = str(args[0])
        with state.reports_lock:
            values = state.reports.get(what)
        if values is None:
            values = {
                "id": (int(state.id),),
                "uid": (str(state.uid),),
                "version": (str(state.version),),
                "update_model": (str(state.update_model),),
            }.get(what)
        if values is None:
            return True
        msg = OSCMessage("/os/probe")
        msg.append(int(state.id), 'i')
        msg.append(what, 's')
        for value in values:
            typed_append(msg, value)
        reply_socket.sendto(msg.getBinary(), (source[0], 5550))
        return True
    if parts[2] == "mute" and args:
        try:
            if int(args[0]) in (0, 1):
                set_mute(int(args[0]), state)
                return True
        except (TypeError, ValueError):
            pass
    return dispatch_admin_verb(parts[2], args, state, reply_socket, source[0])


def lan_listener_loop(state=None):
    state = state or node_state
    while True:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", 6660))
        except OSError as error:
            print("WARNING: CANNOT BIND LAN OSC PORT 6660; RETRYING IN 30 SECONDS:", error)
            sock.close()
            sleep(30)
            continue
        while True:
            try:
                datagram, source = sock.recvfrom(65535)
            except OSError as error:
                print("WARNING: LAN OSC LISTENER FAILED; REBINDING:", error)
                sock.close()
                break
            # One bad datagram from anything on the LAN must never stop the
            # node hearing the dashboard: log it and keep listening.
            try:
                handle_lan_datagram(datagram, source, sock, state)
            except Exception as error:
                print(f"WARNING: LAN OSC message from {source[0]} failed:",
                      f"{type(error).__name__}: {error}")


def config_callback(path='', tags='', args='', source=''):
    # An engine asks /config after opening port 6661 (contract sec 4.2; the
    # SuperCollider reference does, and Pd's bopos~ doesn't yet, so the
    # heartbeat's engine-instance check covers it). Always return the
    # authoritative resolved identity. Seat names and the legacy bopos.devices
    # export never mutate the OS hostname; that belongs only to the exact-UID
    # /os/hostname action.
    msg = OSCMessage("/id")
    msg.append(node_state.id, 'i')
    send_to_engine(msg)
    # The engine started with the stored master in its run context; this
    # gives it the held one, which may be newer.
    send_master_to_engine(node_state)
    create_manifest_modules(node_state)


FRAMEWORK_COMMAND_TIMEOUTS = {
    "authorization": 10,
    "restore": 30,
    "fetch": 120,
    "branch": 15,
    "checkout": 60,
    "pull": 180,
    "submodules": 180,
}


def _framework_environment():
    ssh_command = os.environ.get("GIT_SSH_COMMAND", "ssh")
    if "BatchMode" not in ssh_command:
        ssh_command += " -o BatchMode=yes"
    return dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never",
                GIT_SSH_COMMAND=ssh_command)


def _bounded_command(argv, cwd, timeout, env=None):
    """Run one admin command in its own process group and reap it completely."""
    process = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True,
                               start_new_session=True)

    def terminate_group():
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            return process.communicate(timeout=2)[0] or ""
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            return process.communicate()[0] or ""

    try:
        output, _unused = process.communicate(timeout=timeout)
        return {"returncode": process.returncode, "stdout": output or "",
                "timed_out": False}
    except subprocess.TimeoutExpired as error:
        output = error.output or ""
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        tail = terminate_group()
        return {"returncode": process.returncode, "stdout": output + (tail or ""),
                "timed_out": True}
    except BaseException:
        terminate_group()
        raise


def _restore_active_patch(name):
    target = os.path.join(BOPOS_DIR, "patches", "active_patch.txt")
    temporary = target + ".update"
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(temporary, "w", encoding="utf-8") as destination:
            destination.write(name + "\n")
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, target)
        return True
    except OSError as error:
        print("active patch restoration failed:", error)
        try:
            os.remove(temporary)
        except OSError:
            pass
        return False


def _framework_command(argv, phase, timeout=None):
    timeout = FRAMEWORK_COMMAND_TIMEOUTS[phase] if timeout is None else timeout
    try:
        result = _bounded_command(argv, BOPOS_DIR, timeout, _framework_environment())
    except Exception as error:
        print("{} command failed to start: {}".format(phase, error))
        return {"status": "err", "phase": phase}
    if result["stdout"]:
        print(result["stdout"], end="" if result["stdout"].endswith("\n") else "\n")
    if result["timed_out"]:
        return {"status": "err", "phase": phase + "-timeout"}
    if result["returncode"] != 0:
        return {"status": "err", "phase": phase}
    return None


def converge_framework(branch=None):
    """Trusted in-process orchestration; remains stable across branch checkout."""
    authorization = _framework_command(
        ["/usr/bin/sudo", "-n", "-l", "/usr/bin/systemctl", "reboot"],
        "authorization")
    if authorization:
        return authorization
    try:
        with open(os.path.join(BOPOS_DIR, "patches", "active_patch.txt"),
                  encoding="utf-8") as source_file:
            active_patch = source_file.read().strip()
    except OSError as error:
        print("active patch selection unavailable:", error)
        return {"status": "err", "phase": "active-patch"}

    outcome = None
    try:
        if branch is not None:
            outcome = _framework_command(
                ["git", "check-ref-format", "--branch", branch], "branch")
        remote_ref = "refs/remotes/origin/{}".format(branch) if branch is not None else "@{upstream}"
        if outcome is None:
            fetch = ["git", "-c", "credential.interactive=never", "fetch", "--no-recurse-submodules"]
            if branch is not None:
                fetch += ["origin", "+refs/heads/{0}:refs/remotes/origin/{0}".format(branch)]
            outcome = _framework_command(fetch, "fetch")
        if outcome is None:
            revision, outcome = provision_level.preflight(
                BOPOS_DIR, remote_ref,
                lambda argv, cwd, timeout: _bounded_command(
                    argv, cwd, timeout, _framework_environment()))
        # No tracked file changes until the incoming root-owned requirement
        # has passed. Converge the pinned fetched commit, never a second fetch.
        if outcome is None:
            outcome = _framework_command(["git", "restore", "."], "restore")
        if outcome is None and branch is not None:
            outcome = _framework_command(
                ["git", "checkout", "-B", branch, revision], "checkout")
        if outcome is None and branch is not None:
            outcome = _framework_command(
                ["git", "branch", "--set-upstream-to=origin/{}".format(branch), branch],
                "checkout")
        if outcome is None and branch is None:
            outcome = _framework_command(["git", "merge", "--ff-only", revision], "pull")
        if outcome is None:
            outcome = _framework_command(["git", "submodule", "sync", "--recursive"],
                                         "submodules")
        if outcome is None:
            outcome = _framework_command(
                ["git", "-c", "credential.interactive=never", "submodule", "update",
                 "--init", "--recursive"], "submodules")
    finally:
        if not _restore_active_patch(active_patch):
            outcome = {"status": "err", "phase": "active-patch"}
    return outcome or {"status": "ok", "phase": "converged", "reboot": True}


def update_bopos_callback(path='', tags='', args='', source=''):
    notify_engine("updatebopos")
    print("UPDATE BOPOS!")
    return converge_framework()

def request_power_action(action):
    status = run_command(["/usr/bin/sudo", "-n", "/usr/bin/systemctl", action])
    if status != 0:
        print("ERROR: {} authorization failed; install systemd/bopos-power.sudoers".format(action))
        return False
    return True


def shutdown_callback(path='', tags='', args='', source=''):
    flush_master()
    notify_engine("shutdown")
    print("SHUTDOWN!")
    return request_power_action("poweroff")

def reboot_callback(path='', tags='', args='', source=''):
    flush_master()
    notify_engine("reboot")
    print("REBOOTING")
    return request_power_action("reboot")

def checkout_callback(path, tags, args, source):
    notify_engine("checkout")
    if not args:
        return {"status": "err", "phase": "branch"}
    branch = str(args[0])
    print("checking out: " + branch)
    return converge_framework(branch)

def switch_patch_callback(path='', tags='', args='', source=''):
    patches_dir = os.path.join(BOPOS_DIR, 'patches')
    active_patch_file = os.path.realpath(os.path.join(patches_dir, 'active_patch.txt'))
    if not args or not args[0]:
        print("No patch name provided to /patch")
        return {"status": "err", "phase": "invalid-name"}
    patch_name = args[0].strip()
    if (patch_name.startswith(".")
            or re.fullmatch(r"[A-Za-z0-9_.-]+", patch_name) is None):
        print("Invalid patch name for /patch")
        return {"status": "err", "phase": "invalid-name"}
    patch_path = os.path.join(patches_dir, patch_name)
    patch_manifest, _error = manifest.load(patch_path)
    if not os.path.isdir(patch_path) or patch_manifest is None:
        print(f"Patch '{patch_name}' not found or has no valid bopos.patch.json")
        return {"status": "err", "phase": "not-found"}
    current = open(active_patch_file).read().strip() if os.path.exists(active_patch_file) else None
    print(f"Switching patch: {current} -> {patch_name}")
    msg = OSCMessage("/notify")
    msg.append("updatepatch", 's')
    send_to_engine(msg)

    def select(name):
        temporary = active_patch_file + ".tmp"
        try:
            with open(temporary, 'w') as target:
                target.write(name + '\n')
            os.replace(temporary, active_patch_file)
            return True
        except Exception as error:
            print(f"Failed to write active_patch.txt: {error}")
            try:
                os.remove(temporary)
            except OSError:
                pass
            return False

    if run_command(engine_service.command("stop")) != 0:
        print("Patch switch aborted: failed to stop current engine")
        return {"status": "err", "phase": "stop-failed"}
    hb_wake.set()
    if not select(patch_name):
        start_engine()
        return {"status": "err", "phase": "write-failed"}
    if start_engine() == 0 and engine_alive() == 1:
        print(f"Patch switch complete: {patch_name}")
        hb_wake.set()
        return {"status": "ok", "phase": "switched"}

    print(f"Patch switch failed to start {patch_name}; restoring {current}")
    run_command(engine_service.command("stop"))
    restored = bool(current) and select(current)
    if restored:
        start_engine()
    hb_wake.set()
    return {"status": "err", "phase": "start-failed" if restored else "restore-failed"}


def drop_patch_callback(path='', tags='', args='', source=''):
    if (not args or str(args[0]).startswith(".")
            or re.fullmatch(r"[A-Za-z0-9_.-]+", str(args[0])) is None):
        print("/droppatch requires a valid patch name")
        return {"status": "err", "phase": "invalid-name"}
    name = str(args[0])
    active_path = active_patch_path()
    if active_path is not None and os.path.basename(active_path) == name:
        print("Refusing to remove active patch '{}'".format(name))
        return {"status": "err", "phase": "active-patch"}
    target = os.path.join(BOPOS_DIR, "patches", name)
    try:
        if os.path.islink(target) or os.path.isfile(target):
            os.remove(target)
        elif os.path.isdir(target):
            shutil.rmtree(target)
        print("Dropped patch '{}'".format(name))
        warm_patch_cache()
    except OSError as error:
        print("Failed to drop patch '{}': {}".format(name, error))
        return {"status": "err", "phase": "remove-failed"}
    return {"status": "ok", "phase": "dropped"}


def drop_assets_callback(path='', tags='', args='', source=''):
    if not args or not identity.valid_asset_slot(str(args[0])):
        print("/dropassets requires a valid asset slot")
        return {"status": "err", "phase": "invalid-name"}
    slot = str(args[0])
    target = os.path.join(BOPOS_DIR, "assets", slot)
    try:
        if os.path.islink(target) or os.path.isfile(target):
            os.remove(target)
        elif os.path.isdir(target):
            shutil.rmtree(target)
        print("Dropped asset slot '{}'".format(slot))
    except OSError as error:
        print("Failed to drop asset slot '{}': {}".format(slot, error))
        return {"status": "err", "phase": "remove-failed"}
    return {"status": "ok", "phase": "dropped"}


def restart_engine_callback(path='', tags='', args='', source=''):
    notify_engine("restart-engine")
    print("RESTARTING ENGINE")
    start_engine("restart", no_block=True)


def store_callback(path='', tags='', args='', source=''):
    # engine-side persistence: PD routes `store <key> <values...>` here
    if args:
        node_state.store.put(str(args[0]), list(args[1:]))


def load_callback(path='', tags='', args='', source=''):
    # reply goes to PD on 6661 as /load <key> <values...>
    if not args:
        return
    msg = OSCMessage("/load")
    msg.append(str(args[0]), 's')
    for value in node_state.store.get(str(args[0])):
        typed_append(msg, value)
    send_to_engine(msg)


def report_callback(path='', tags='', args='', source=''):
    if len(args) < 2 or re.fullmatch(r"[A-Za-z0-9_-]+", str(args[0])) is None:
        return
    with node_state.reports_lock:
        node_state.reports[str(args[0])] = tuple(args[1:])


def log_callback(path='', tags='', args='', source=''):
    # /log <stream> <values...> on localhost 7770 (contract sec 4.2) -- a
    # patch appends one entry to the named node-side log stream. The node
    # stamps it at receipt. Fire-and-forget, no reply. An invalid or missing
    # stream name is dropped with a logged warning by nodelog.append, never
    # fatal. Destination (internal/usb) is stitch 4's concern; here it is the
    # internal default.
    if not args:
        print("WARNING: /log received with no stream")
        return
    nodelog.append(str(args[0]), list(args[1:]))


# /os/* admin verbs on the 6660 LAN listener call these implementation
# functions directly. Engines otherwise cannot issue administrative
# commands, except for the bounded /admin request on 7770 (contract sec
# 4.2, v1.7) dispatched via ENGINE_ADMIN_VERBS below, which reuses these
# same callbacks.
LIFECYCLE_VERBS = {
    "reboot": reboot_callback,
    "shutdown": shutdown_callback,
    "restart-engine": restart_engine_callback,
}
PROVISION_VERBS = {
    "updatebopos": update_bopos_callback,
    "checkout": checkout_callback,
    "patch": switch_patch_callback,
    "droppatch": drop_patch_callback,
    "dropassets": drop_assets_callback,
}

# Engine-sent /admin action -> the same implementation callback the LAN
# /os/* verbs use (contract sec 4.2, v1.7). Bounded: only these three names.
ENGINE_ADMIN_VERBS = {
    "update-bopos": update_bopos_callback,
    "shutdown": shutdown_callback,
    "reboot": reboot_callback,
}


def admin_callback(path='', tags='', args='', source=''):
    # /admin <action> on localhost 7770 -- a patch running on the node may
    # request the same handful of node-lifecycle actions the dashboard
    # already triggers over 6660/os/*. No selector, no reply to the engine:
    # these actions are terminal or restart the engine anyway. run_admin_verb
    # is called with reply_socket=None/requester=None, so its rev_reply path
    # is skipped safely; outcome receipts still flow to the LAN model where
    # a real dashboard-originated requester exists. Unknown/missing actions
    # are logged and otherwise ignored, never fatal.
    if not args:
        print("WARNING: /admin received with no action")
        return
    action = str(args[0])
    callback = ENGINE_ADMIN_VERBS.get(action)
    if callback is None:
        print(f"WARNING: /admin unknown action: {action}")
        return
    threading.Thread(target=run_admin_verb,
                     args=(callback, [], node_state),
                     daemon=True).start()


def fire_event_to_engine(identity, elements):
    # Absolute shared time stays in Python. The engine sees only the relative,
    # selector-free event fire and its typed fields.
    msg = OSCMessage("/e/" + identity)
    for element in manifest.event_values(elements):
        tag = "s" if isinstance(element, str) else "i" if isinstance(element, int) else "f"
        msg.append(element, tag)
    send_to_engine(msg)


sync_state = SyncState()
event_scheduler = EventScheduler(sync_state, fire_event_to_engine)
param_generator = paramgen.GeneratorEngine(
    lambda identity, args: relay_provided_term("/p/" + identity, args), sync_state)


def terminate(signum, _frame):
    """systemd's stop: store the latest master, then die as before.

    The flush runs on its own thread with a short wait: the signal may land
    while this (main) thread holds master_lock, and a stop must never hang.
    """
    try:
        writer = threading.Thread(target=flush_master, daemon=True)
        writer.start()
        writer.join(2.0)
    finally:
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)


def exit_handler():
    print("exiting.  closing server...")
    try:
        flush_master()
    except Exception as error:
        print("WARNING: could not store master on exit:", error)
    event_scheduler.stop()
    param_generator.close()
    nodelog.close()
    if hasattr(node_state, 'io_control'):
        node_state.io_control.close()
    if hasattr(node_state, 'io_stream'):
        node_state.io_stream.close()
    server.close()
    if io_server is not None:
        io_server.close()


server.addMsgHandler( "/config", config_callback )
server.addMsgHandler( "/store", store_callback )
server.addMsgHandler( "/load", load_callback )
server.addMsgHandler( "/report", report_callback )
server.addMsgHandler( "/log", log_callback )
server.addMsgHandler( "/admin", admin_callback )

atexit.register(exit_handler)
io_server = None

if __name__ == "__main__":
    control = node_io()
    io_server = io_stream.BridgeReplyServer(('127.0.0.1', 7771), node_stream())
    for address in ('/io/scanned', '/io/registry', '/io/error', '/io/written', '/io/reinitialized'):
        io_server.addMsgHandler(address, io_callback)
    threading.Thread(target=io_server.serve_forever, daemon=True).start()
    control.refresh()
    server.timeout = 1.0
    event_scheduler.start()
    initialise_asset_cache()
    initialise_patch_cache()
    # Persistent Device enabled is enforced as the helper comes up, before or
    # alongside the independently managed engine launch.
    enforce_mute(not output_enabled(node_state), node_state)
    signal.signal(signal.SIGTERM, terminate)
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    threading.Thread(target=lan_listener_loop, daemon=True).start()
    while True:
        server.handle_request()
