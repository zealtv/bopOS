#!/usr/bin/env python3
"""Run several audible bopOS virtual nodes behind one LAN command socket."""

# VirtualNode is a dataclass, so its field annotations are evaluated when the
# class body runs. `subprocess.Popen | None` is therefore a runtime TypeError
# on Python < 3.10 -- an import-time death that takes the whole supervisor
# with it before send_ready(). Deferring annotations costs nothing here and
# keeps the child launchable on whatever interpreter the dashboard runs (61).
from __future__ import annotations

import argparse
import heapq
import ipaddress
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field

from pythonosc import osc_message, osc_message_builder


REPO_DIR = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO_DIR, "python"))
import manifest as patch_manifest  # noqa: E402
import udp_datagram  # noqa: E402
import identity  # noqa: E402
import audition_geometry  # noqa: E402
sys.path.append(os.path.join(REPO_DIR, "dashboard"))
import workspace as workspace_paths  # noqa: E402
import audition_matrix  # noqa: E402
import asset_slots  # noqa: E402
import paramgen  # noqa: E402
import pointfield  # noqa: E402
import relay  # noqa: E402
import runcontext  # noqa: E402
import groups as group_protocol  # noqa: E402
import audio_config  # noqa: E402
import node_protocol  # noqa: E402

DEFAULT_MANIFEST = os.path.join(REPO_DIR, "patches", "demo-pd", "bopos.patch.json")
VERSION = "audition-2"
HOSTNAME_RE = node_protocol.HOSTNAME_RE

PD_BUNDLE_RE = re.compile(r"^Pd-(\d+)\.(\d+)-(\d+)\.app$")
PD_APP_DIRS = ("/Applications",)
PD_FALLBACK_PATHS = ("/opt/homebrew/bin/pd", "/usr/local/bin/pd")


class PdBinaryError(RuntimeError):
    """No usable Pure Data executable could be resolved."""


def _executable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def pd_bundle_candidates(app_dirs=PD_APP_DIRS):
    """Every /Applications/Pd-MAJOR.MINOR-PATCH.app binary, newest first.

    Sorted on the parsed integer tuple, so Pd-0.56-2 beats Pd-0.9-1 and
    Pd-0.55-10 beats Pd-0.55-2 -- both of which a string sort gets backwards.
    """
    found = []
    for app_dir in app_dirs:
        try:
            entries = os.listdir(app_dir)
        except OSError:
            continue
        for entry in sorted(entries):
            match = PD_BUNDLE_RE.match(entry)
            if not match:
                continue
            version = tuple(int(part) for part in match.groups())
            binary = os.path.join(app_dir, entry, "Contents", "Resources", "bin", "pd")
            found.append((version, binary))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def resolve_pd_bin(explicit=None, platform=None, app_dirs=PD_APP_DIRS):
    """Resolve the Pure Data executable, or return None if there isn't one.

    An explicit --pd-bin wins outright and is never second-guessed. Otherwise
    darwin prefers the highest installed Pd-*.app bundle, then PATH, then the
    usual Homebrew locations; every other platform resolves through PATH.
    """
    if explicit:
        return explicit
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        for _version, binary in pd_bundle_candidates(app_dirs):
            if _executable(binary):
                return binary
    found = shutil.which("pd")
    if found:
        return found
    if platform == "darwin":
        for path in PD_FALLBACK_PATHS:
            if _executable(path):
                return path
    return None


def describe_pd_candidates(app_dirs=PD_APP_DIRS):
    """Human-readable account of what the resolver looked at, for errors."""
    bundles = [binary for _version, binary in pd_bundle_candidates(app_dirs)]
    if bundles:
        return "bundles seen: " + ", ".join(bundles)
    return f"no Pd-*.app bundles in {', '.join(app_dirs)}"


def pd_search_flags(repo_dir=REPO_DIR):
    """Absolute -path flags for the framework: pd/, pd/bop and pd/bop/babs.

    A patch's own declares (../../pd and friends) find these only when a pd
    folder or link sits beside its patches folder. These flags cover a patch
    launched from anywhere else: pd/ alone loses every bop.* abstraction, and
    babs.* objects named without their folder need pd/bop/babs too.
    """
    pd_dir = os.path.join(repo_dir, "pd")
    flags = []
    for folder in (pd_dir, os.path.join(pd_dir, "bop"), os.path.join(pd_dir, "bop", "babs")):
        flags += ["-path", folder]
    return flags


def osc_datagram(address, *args):
    builder = osc_message_builder.OscMessageBuilder(address=address)
    for value in args:
        if isinstance(value, int):
            builder.add_arg(value, arg_type="i")
        else:
            builder.add_arg(str(value), arg_type="s")
    return builder.build().dgram


def osc_float_datagram(address, values):
    builder = osc_message_builder.OscMessageBuilder(address=address)
    for value in values:
        builder.add_arg(float(value), arg_type="f")
    return builder.build().dgram


def matches(selector, device_id, memberships=()):
    return group_protocol.selector_matches(selector, device_id, memberships)


@dataclass
class VirtualNode:
    index: int
    device_id: int
    uid: str
    engine_port: int
    name: str = ""
    positions: tuple = ()
    points: dict = field(default_factory=dict)
    groups: tuple = ()
    device_enabled: bool = True
    mute_all: bool = False
    master: float = 1.0
    process: subprocess.Popen | None = None
    param_generator: paramgen.GeneratorEngine | None = None
    audio_config: dict = field(default_factory=lambda: {
        "card": "Simulated", "mixer_control": "Master",
        "sample_rate": 44100, "period_size": 512, "nperiods": 2,
    })
    audio_active: dict = field(default_factory=lambda: {
        "card": "Simulated", "mixer_control": "Master",
        "sample_rate": 44100, "period_size": 512, "nperiods": 2,
    })
    audio_status: str = "active"
    audio_error: str | None = None

    def engine_alive(self, no_engine):
        if no_engine:
            return 0
        return int(self.process is not None and self.process.poll() is None)


class AuditionRig:
    def __init__(self, args):
        self.args = args
        self._pd_bin = None
        self.running = True
        self.started = time.monotonic()
        self.nodes = [
            VirtualNode(i, args.id_base + i, f"audition-{i + 1:04d}",
                        args.engine_port_base + i)
            for i in range(args.devices)
        ]
        _patch_dir, loaded = self._load_patch()
        self.param_declarations = {
            patch_manifest.qualify_param(declaration): declaration
            for declaration in patch_manifest.params_of(loaded)
        }
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.bind((args.bind, args.cmd_port))
        self.sock.settimeout(0.1)
        self.local_target = args.engine_host
        self.report_target = (args.target, args.report_port)
        self.listener = None
        self.editor_element = 0
        self.pending_events = []
        self.event_sequence = itertools.count()
        for node in self.nodes:
            node.param_generator = paramgen.GeneratorEngine(
                lambda identity, values, target=node: self.send_engine(
                    target, f"/p/{identity}", values),
                None,
            )

    def _load_patch(self):
        cached = getattr(self, "_loaded_patch", None)
        if cached is not None:
            return cached
        path = os.path.realpath(self.args.manifest)
        if os.path.basename(path) != patch_manifest.MANIFEST_NAME:
            raise ValueError("--manifest must name a bopos.patch.json file")
        patch_dir = os.path.dirname(path)
        loaded, error = patch_manifest.load(patch_dir)
        if loaded is None:
            raise ValueError(error)
        self._loaded_patch = (patch_dir, loaded)
        return self._loaded_patch

    def patch_listing(self):
        """Return the host-backed inventory exposed by every virtual node."""
        active_dir, _loaded = self._load_patch()
        active_name = os.path.basename(active_dir)
        listing = []
        try:
            names = sorted(os.listdir(self.args.patches_dir))
        except OSError:
            names = []
        for name in names:
            path = os.path.join(self.args.patches_dir, name)
            if not os.path.isdir(path) or os.path.islink(path):
                continue
            manifest, _error = patch_manifest.load(path)
            entry = node_protocol.patch_row(name, name == active_name, manifest is not None)
            try:
                # real host directories, so the real identity (contract sec 7, v1.4)
                entry["fingerprint"] = identity.fingerprint(path)
            except OSError:
                pass
            listing.append(entry)
        if not any(item["name"] == active_name for item in listing):
            entry = {"name": active_name, "active": True,
                     "manifest": True}
            try:
                entry["fingerprint"] = identity.fingerprint(active_dir)
            except OSError:
                pass
            listing.append(entry)
            listing.sort(key=lambda item: item["name"])
        return listing

    def assets_dir(self):
        return getattr(self.args, "assets_dir", None) or os.path.join(REPO_DIR, "assets")

    def engine_command(self, node, patch_dir, loaded, context=None):
        entrypoint = os.path.join(patch_dir, loaded["entrypoint"])
        if context is None:
            context = runcontext.generate(os.path.basename(patch_dir),
                                          patches_dir=os.path.dirname(patch_dir),
                                          assets_dir=self.assets_dir())
        if self.args.engine_command:
            values = {
                "entrypoint": entrypoint,
                "port": str(node.engine_port),
                "id": str(node.device_id),
            }
            try:
                return [part.format(**values) for part in shlex.split(self.args.engine_command)]
            except KeyError as error:
                allowed = "{entrypoint}, {port}, {id}"
                raise ValueError(
                    f"unknown --engine-command placeholder {error}; allowed: {allowed}"
                ) from error

        engine = self.args.engine or loaded["engine"]
        if engine == "pd":
            backend = []
            if self.args.audio_backend == "coreaudio":
                backend = ["-pa"]
            elif self.args.audio_backend == "jack":
                backend = ["-jack"]
            startup = (
                f"; BOPOS_ENGINE_PORT {node.engine_port}; "
                f"bopos-context seed {context['seed']}; "
                f"bopos-context run-id {context['run_id']}; "
                f"bopos-context patch {os.path.basename(patch_dir)}; "
                f"bopos-context assets {asset_slots.fudi_list(context['assets'])}; "
                f"bopos-context version {context['version']}; "
                f"bopos-context patch-fingerprint {context['patch_fingerprint']}; "
                f"bopos-context groups "
                f"{' '.join(str(g) for g in group_protocol.wire_groups(node.groups))}"
            )
            gui = [] if getattr(self.args, "edit", False) else ["-nogui"]
            return [self.pd_binary(), *gui, *backend, *pd_search_flags(),
                    "-open", entrypoint, "-send", startup]
        return [engine, entrypoint]

    def pd_binary(self):
        """The Pure Data executable to launch, or a named error saying why not."""
        if self._pd_bin is None:
            resolved = resolve_pd_bin(self.args.pd_bin)
            if not _executable(resolved):
                tried = resolved or "(nothing)"
                raise PdBinaryError(
                    f"no usable Pure Data executable: tried {tried}; "
                    f"{describe_pd_candidates()}; pass --pd-bin to name one")
            self._pd_bin = resolved
        return self._pd_bin

    def start_engines(self):
        if self.args.no_engine:
            return
        patch_dir, loaded = self._load_patch()
        if not self.args.engine_command and (self.args.engine or loaded["engine"]) == "pd":
            self.pd_binary()
        for node in self.nodes:
            context = runcontext.generate(os.path.basename(patch_dir),
                                          patches_dir=os.path.dirname(patch_dir),
                                          assets_dir=self.assets_dir())
            command = self.engine_command(node, patch_dir, loaded, context)
            env = os.environ.copy()
            env.update({
                "BOPOS_ENGINE_PORT": str(node.engine_port),
                "BOPOS_ACTIVEPATCH": os.path.basename(patch_dir),
                "BOPOS_ASSETS": asset_slots.json_list(context["assets"]),
                "BOPOS_AUDITION_ID": str(node.device_id),
                "BOPOS_SEED": str(context["seed"]),
                "BOPOS_RUN_ID": context["run_id"],
                "BOPOS_VERSION": context["version"],
                "BOPOS_PATCH_FINGERPRINT": context["patch_fingerprint"],
                "BOPOS_GROUPS": " ".join(
                    str(g) for g in group_protocol.wire_groups(node.groups)),
            })
            node.process = subprocess.Popen(command, env=env, start_new_session=True)
            print(f"audition: id={node.device_id} port={node.engine_port} "
                  f"pid={node.process.pid}", flush=True)

    def send_heartbeat(self, node):
        packet = osc_datagram("/hb", node.uid, node.device_id, VERSION,
                              node.engine_alive(self.args.no_engine))
        self.sock.sendto(packet, self.report_target)

    def send_protocol_reply(self, source, reply):
        address, values, tags = reply
        builder = osc_message_builder.OscMessageBuilder(address=address)
        for value, tag in zip(values, tags):
            builder.add_arg(value, arg_type=tag)
        udp_datagram.sendto(self.sock, builder.build().dgram,
                            (source[0], self.args.report_port), f"{address} reply")

    def send_report(self, node, source):
        patch_dir, loaded = self._load_patch()
        reply = node_protocol.report(
            uid=node.uid,
            hostname=node.name or node.uid,
            engine=loaded["engine"],
            has_i2c=False,
            io=dict(bus=None, scanned=False, addresses=[], modules={
                row['name']: dict(type=row['type'], address=row['address'],
                                  state='missing', error=None)
                for row in loaded.get('io_modules', [])}),
            has_wifi=False,
            audio_channels=2,
            screen="screen" in loaded.get("caps", []),
            patch=os.path.basename(patch_dir),
            uptime=int(time.monotonic() - self.started),
            git_rev=VERSION,
            update_model="ephemeral",
            groups=list(getattr(node, "groups", ())),
            device_enabled=bool(node.device_enabled),
            mute_all=bool(node.mute_all),
            output_enabled=bool(node.device_enabled and not node.mute_all),
            audio={
                "configured": dict(node.audio_config),
                "active": dict(node.audio_active),
                "cards": [{
                    "id": "Simulated", "index": 0,
                    "label": "Simulated stereo output",
                    "mixer_controls": ["Master"],
                }],
                "status": node.audio_status,
                "error": node.audio_error,
            },
            performance=bool(getattr(node, 'performance', False)),
            log=dict(destination='internal', effective='internal', usb_present=False),
            wifi={'managed': False},
        )
        self.send_protocol_reply(source, reply)

    def send_rev(self, node, source):
        self.send_protocol_reply(source, node_protocol.revision(VERSION, 'ephemeral', node.uid))

    def uid_admin(self, node, member, args, source):
        allowed = node_protocol.UID_ADMIN_VERBS
        if member == "enabled" and len(args) == 1:
            value = node_protocol.switch(args[0])
            if value is None:
                return
            node.device_enabled = bool(value)
            self.send_protocol_reply(source,
                node_protocol.enabled(node.uid, value, node.device_enabled and not node.mute_all))
            return
        if member == "hostname" and len(args) == 1:
            hostname = str(args[0])
            if HOSTNAME_RE.fullmatch(hostname) is None:
                return
            node.name = hostname
            self.send_protocol_reply(source, node_protocol.hostname(node.uid, hostname, 'ok'))
            self.send_heartbeat(node)
            return
        if member == "audio-config" and len(args) == 1:
            cards = [{
                "id": "Simulated", "index": 0,
                "label": "Simulated stereo output",
                "mixer_controls": ["Master"],
            }]
            try:
                candidate = audio_config.validate(json.loads(str(args[0])), cards)
                node.audio_config = candidate
                node.audio_active = dict(candidate)
                node.audio_status = "active"
                node.audio_error = None
                status, phase = "ok", "applied"
            except (ValueError, TypeError) as error:
                node.audio_status = "error"
                node.audio_error = str(error)
                status, phase = "err", "invalid"
            payload = {
                "configured": dict(node.audio_config),
                "active": dict(node.audio_active),
                "cards": cards,
                "status": node.audio_status,
                "error": node.audio_error,
            }
            self.send_protocol_reply(source,
                node_protocol.json_reply('/os/audio-config', payload, node.uid, status, phase))
            return
        if member not in allowed or args:
            return
        if member == "identify":
            self.send_engine(node, "/notify", ("identify",))
        elif member == "report":
            self.send_report(node, source)
        elif member == "unassign":
            node.groups = ()
            node.device_id = -1
            node.positions = ()
            self.send_id(node)
            self.send_groups(node)
            self.send_matrix(node)
            self.send_heartbeat(node)
        else:
            # Audition nodes are ephemeral processes; model attribution without
            # ever applying a destructive host lifecycle action.
            self.send_rev(node, source)

    def send_heartbeats(self):
        for node in self.nodes:
            self.send_heartbeat(node)
            # A periodic full-state resend lets a restarted/reconnected engine
            # converge without requiring another dashboard movement.
            if self.listener is not None:
                self.send_id(node)
            self.send_matrix(node)

    def send_ready(self):
        ready = ((VERSION, "edit") if getattr(self.args, "edit", False)
                 else (VERSION,))
        self.sock.sendto(osc_datagram("/audition/ready", *ready),
                         ("127.0.0.1", self.args.report_port))

    def send_id(self, node):
        self.sock.sendto(osc_datagram("/id", node.device_id),
                         (self.local_target, node.engine_port))

    def matrix_for_node(self, node):
        if not node.positions:
            return audition_matrix.IDENTITY
        if len(node.positions) > 2:
            # The fleet assignment is true-N, but Wave 1 audition is fixed
            # stereo. Preserve assignment state and bypass unsupported shapes.
            return audition_matrix.IDENTITY
        try:
            terms = audition_geometry.terms_for_positions(self.listener, node.positions)
            return audition_matrix.matrix_for_positions(terms)
        except ValueError:
            return audition_matrix.IDENTITY

    def send_matrix(self, node):
        # Before the first valid listener frame the PD adapter's load-time
        # identity is authoritative; silence on this private plane means hold.
        if self.listener is None:
            return
        frame = audition_matrix.matrix_frame(self.matrix_for_node(node))
        self.sock.sendto(osc_float_datagram(frame[0], frame[1:]),
                         (self.local_target, node.engine_port))

    def send_engine(self, node, address, args=()):
        builder = osc_message_builder.OscMessageBuilder(address=address)
        for value in args:
            builder.add_arg(value)
        self.sock.sendto(builder.build().dgram,
                         (self.local_target, node.engine_port))

    @staticmethod
    def effective_master(node):
        """Audition's engine-facing output gate for execution MUTE ALL."""
        return 0.0 if node.mute_all else node.master

    def set_master(self, node, value):
        """Retain requested master while sending its mute-composed value."""
        try:
            node.master = float(value)
        except (TypeError, ValueError):
            return False
        self.send_engine(node, "/os/master", (self.effective_master(node),))
        return True

    def set_mute_all(self, node, value):
        """Apply MUTE ALL without exposing the framework mute verb to engines."""
        requested_mute = bool(value)
        try:
            self.send_engine(node, "/os/master", (0.0 if requested_mute else node.master,))
        except OSError:
            return False
        node.mute_all = requested_mute
        return True

    def send_groups(self, node):
        # Mirrors bopos.py's send_groups_to_engine: full, sentinel-shaped
        # membership list on every successful membership change (engine
        # group-context amendment, 2026-07-20).
        self.send_engine(node, "/groups", group_protocol.wire_groups(node.groups))

    def send_point_values(self, node, changed, removed=()):
        if not node.positions:
            return
        entries = pointfield.decompose(changed, node.positions)
        if self.args.edit:
            entries = [(point_id, self.editor_element, value)
                       for point_id, _element, value in entries]
            entries += [(point_id, self.editor_element, 0.0)
                        for point_id in sorted(removed)]
        else:
            for point_id in sorted(removed):
                for index in range(len(node.positions)):
                    entries.append((point_id, index, 0.0))
        for point_id, element, value in entries:
            self.send_engine(node, "/pt", (int(point_id), int(element), float(value)))

    def set_editor_element(self, params, source):
        if not self.args.edit or not self._loopback(source) or not params:
            return
        try:
            element = int(params[0])
        except (TypeError, ValueError):
            return
        # Current devices have one or two elements; positions support any number.
        # Widen this editor limit when a device needs more.
        if element not in (0, 1) or element == self.editor_element:
            return
        previous = self.editor_element
        for node in self.nodes:
            for point_id in sorted(node.points):
                self.send_engine(node, "/pt", (int(point_id), previous, 0.0))
        self.editor_element = element
        for node in self.nodes:
            self.send_point_values(node, node.points)

    def apply_points(self, parts, params):
        parsed = pointfield.parse_wire(parts, params)
        if parsed is None:
            return
        kind, payload = parsed
        for node in self.nodes:
            if kind == "frame":
                removed = set(node.points) - set(payload)
                node.points = dict(payload)
                changed = payload
            elif kind == "set":
                point_id, point = payload
                node.points[point_id] = point
                removed = set()
                changed = {point_id: point}
            else:
                removed = {payload} if payload in node.points else set()
                node.points.pop(payload, None)
                changed = {}
            self.send_point_values(node, changed, removed)

    def schedule_event(self, parts, params):
        identity_parts = parts[2:]
        identity = "/".join(identity_parts)
        if (len(identity_parts) > patch_manifest.MAX_PARAM_SEGMENTS
                or any(patch_manifest.PARAM_NAME.fullmatch(part) is None
                       for part in identity_parts)
                or len(identity.encode("ascii")) > patch_manifest.MAX_PARAM_IDENTITY_BYTES
                or not 1 <= len(params) <= patch_manifest.MAX_EVENT_FIELDS + 1
                or not isinstance(params[0], str)):
            return
        try:
            deadline = int(params[0])
            elements = tuple(patch_manifest.event_values(params[1:]))
        except (TypeError, ValueError):
            return
        matched = [
            node for node in self.nodes
            if matches(parts[0], node.device_id, getattr(node, "groups", ()))
        ]
        if params[0] == "0":
            for node in matched:
                self.fire_event(node, identity, elements)
            return
        for node in matched:
            heapq.heappush(
                self.pending_events,
                (deadline, next(self.event_sequence), node, identity, elements))

    def dispatch_due_events(self):
        now = time.monotonic_ns()
        while self.pending_events and self.pending_events[0][0] <= now:
            _deadline, _sequence, node, identity, elements = heapq.heappop(
                self.pending_events)
            self.fire_event(node, identity, elements)

    def fire_event(self, node, identity, elements):
        normalized = tuple(patch_manifest.event_values(elements))
        self.send_engine(node, "/e/" + identity, normalized)
        values = " ".join(str(value) for value in normalized)
        suffix = f" elements={values}" if values else ""
        print(f"audition: id={node.device_id} event {identity} fired "
              f"fire_mono={time.monotonic_ns()}{suffix}", flush=True)

    def send_ids(self):
        for node in self.nodes:
            self.send_id(node)
            self.send_matrix(node)

    @staticmethod
    def _loopback(source):
        if source is None:
            return False
        try:
            return ipaddress.ip_address(source[0]).is_loopback
        except (ValueError, TypeError, IndexError):
            return False

    @staticmethod
    def _assignment(params):
        return node_protocol.assignment(params)

    def apply_assignment(self, selector, params):
        assignment = self._assignment(params)
        if assignment is None:
            return
        uid, device_id, name, positions = assignment
        for node in self.nodes:
            if (not matches(selector, node.device_id, getattr(node, "groups", ()))
                    or uid != node.uid):
                continue
            if (node.device_id == device_id and node.name == name
                    and node.positions == positions):
                continue
            changing_seat = node.device_id != device_id
            if changing_seat:
                node.groups = ()
            node.device_id = device_id
            node.name = name
            node.positions = positions
            self.send_id(node)
            if changing_seat:
                self.send_groups(node)
            self.send_matrix(node)
            self.send_point_values(node, node.points)
            self.send_heartbeat(node)

    def apply_listener(self, params, source):
        if not self._loopback(source):
            return
        try:
            listener = audition_geometry.listener_from_frame(params)
        except ValueError:
            return
        self.listener = listener
        for node in self.nodes:
            self.send_matrix(node)

    def relay(self, datagram, source=None):
        # Engines see only the ratified selector-stripped surface. Framework
        # mute stays below the engines (production mutes the hardware mixer),
        # so /os/mute is deliberately not relayed here.
        try:
            message = osc_message.OscMessage(datagram)
        except (osc_message.ParseError, ValueError, IndexError):
            return
        parts = [part for part in message.address.split("/") if part]
        if parts == ["audition", "listener"]:
            self.apply_listener(message.params, source)
            return
        if parts == ["audition", "editor-element"]:
            self.set_editor_element(message.params, source)
            return
        if len(parts) >= 3 and parts[1] == "e":
            self.schedule_event(parts, message.params)
            return
        if parts and parts[0] == "pt":
            self.apply_points(parts, message.params)
            return
        if parts == ["all", "os", "to"]:
            if len(message.params) < 2:
                return
            for node in self.nodes:
                envelope = node_protocol.uid_envelope(node.uid, message.params)
                if envelope is not None:
                    self.uid_admin(node, *envelope, source)
            return
        if parts == ["all", "os", "groups"]:
            if not message.params or not isinstance(message.params[0], str):
                return
            memberships = group_protocol.group_ids(message.params[1:])
            if memberships is None:
                return
            reply_host = source[0] if source is not None else self.args.target
            for node in self.nodes:
                if node.uid != message.params[0]:
                    continue
                node.groups = memberships
                self.send_groups(node)
                self.send_protocol_reply((reply_host, 0), node_protocol.memberships(node.uid, memberships))
            return
        if len(parts) < 3:
            return
        selector = parts[0]
        shaped = relay.shape_provided_term(parts, message.params)
        if shaped is not None:
            address, args = shaped
            if address == "/os/master":
                for node in self.nodes:
                    if matches(selector, node.device_id, getattr(node, "groups", ())):
                        self.set_master(node, args[0])
                return
            if address.startswith("/p/"):
                identity = address[3:]
                declaration = self.param_declarations.get(identity)
                param_type = patch_manifest.param_wire_type(declaration)
                if param_type in ("f", "i"):
                    try:
                        spec = paramgen.parse_message(args, param_type)
                    except paramgen.ParamGrammarError as error:
                        print(f"WARNING: {address} parameter grammar: {error}",
                              flush=True)
                        return
                    for node in self.nodes:
                        if matches(selector, node.device_id,
                                   getattr(node, "groups", ())):
                            node.param_generator.apply(identity, spec, declaration)
                    return
            builder = osc_message_builder.OscMessageBuilder(address=address)
            for value in args:
                builder.add_arg(value)
            forwarded = builder.build().dgram
            for node in self.nodes:
                if matches(selector, node.device_id, getattr(node, "groups", ())):
                    self.sock.sendto(forwarded, (self.local_target, node.engine_port))
            return
        if len(parts) != 3:
            return
        if parts[1:] == ["os", "assign"]:
            if selector == "all":
                self.apply_assignment(selector, message.params)
            return
        if parts[1:] == ["os", "params"]:
            patch_dir, _loaded = self._load_patch()
            manifest_text = patch_manifest.raw(patch_dir)
            if manifest_text is None:
                return
            # Compact on the wire: one datagram must hold the whole manifest,
            # and the saved file's indentation can be a third of its bytes.
            packet = osc_datagram("/os/params", udp_datagram.compact_json(manifest_text))
            reply_host = source[0] if source is not None else self.args.target
            for node in self.nodes:
                if matches(selector, node.device_id, getattr(node, "groups", ())):
                    udp_datagram.sendto(self.sock, packet, (reply_host, self.args.report_port),
                                        "/os/params reply (the patch manifest)")
            return
        if parts[1:] == ["os", "patches"]:
            packet = osc_datagram("/os/patches", json.dumps(
                self.patch_listing(), separators=(",", ":")))
            reply_host = source[0] if source is not None else self.args.target
            for node in self.nodes:
                if matches(selector, node.device_id, getattr(node, "groups", ())):
                    udp_datagram.sendto(self.sock, packet, (reply_host, self.args.report_port),
                                        "/os/patches reply")
            return
        if parts[1:] == ["os", "identify"]:
            uid = str(message.params[0]) if message.params else None
            packet = osc_datagram("/notify", "identify")
            for node in self.nodes:
                if (matches(selector, node.device_id, getattr(node, "groups", ()))
                        and uid in (None, node.uid)):
                    self.sock.sendto(packet, (self.local_target, node.engine_port))
            return
        if parts[1:] == ["os", "mute"] and message.params:
            try:
                value = int(message.params[0])
            except (TypeError, ValueError):
                return
            if value not in (0, 1):
                return
            for node in self.nodes:
                if matches(selector, node.device_id, getattr(node, "groups", ())):
                    self.set_mute_all(node, value)
            return

    def stop(self):
        for node in self.nodes:
            if node.param_generator is not None:
                node.param_generator.close()
        # Snapshot once while engines still own their children. Per-process
        # pgrep calls scale with the fleet and can consume the dashboard's
        # entire five-second supervisor grace period before any TERM is sent.
        parents = self._process_parents()
        descendants = set()
        for node in self.nodes:
            if node.process is not None:
                descendants.update(self._descendant_pids(node.process.pid, parents))
        for node in self.nodes:
            process = node.process
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
        # GUI engines and watchdogs may start their own process groups. Signal
        # the captured descendants now, rather than waiting for every parent.
        for pid in descendants:
            try:
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        deadline = time.monotonic() + self.args.stop_timeout
        for node in self.nodes:
            process = node.process
            if process is None:
                continue
            remaining = max(0, deadline - time.monotonic())
            try:
                process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                process.wait()
        # One deadline for the whole fleet, including descendants. Zombies
        # have already stopped; only their new parent can reap them.
        pending = descendants
        while pending:
            snapshot = self._process_parents()
            if not snapshot:
                break       # a failed snapshot can't tell who is gone: go on to SIGKILL
            pending.intersection_update(snapshot)
            if not pending or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        for pid in pending:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        self.sock.close()

    @staticmethod
    def _process_parents():
        """Map pid to parent pid for live processes; {} when `ps` fails.

        A listing always holds at least `ps` itself, so {} means "can't tell".
        Shutdown must go on without it."""
        try:
            result = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,stat="], check=True, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except (OSError, subprocess.SubprocessError):
            return {}
        parents = {}
        for line in result.stdout.splitlines():
            try:
                pid, parent, state = line.split()
                if not state.startswith("Z"):
                    parents[int(pid)] = int(parent)
            except ValueError:
                continue
        return parents

    @staticmethod
    def _descendant_pids(pid, parents):
        children = {}
        for child, parent in parents.items():
            children.setdefault(parent, []).append(child)
        found, pending = set(), [pid]
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in found:
                    found.add(child)
                    pending.append(child)
        return found

    def run(self):
        try:
            self.start_engines()
            self.send_ready()
            next_hb = 0.0
            ids_sent = False
            while self.running:
                now = time.monotonic()
                self.dispatch_due_events()
                if now >= next_hb:
                    self.send_heartbeats()
                    next_hb = now + self.args.hb_interval
                if not ids_sent and now - self.started >= self.args.catchup_secs:
                    self.send_ids()
                    ids_sent = True
                timeout = 0.1
                if self.pending_events:
                    until_event = (
                        self.pending_events[0][0] - time.monotonic_ns()) / 1e9
                    timeout = max(0.001, min(timeout, until_event))
                self.sock.settimeout(timeout)
                try:
                    datagram, source = self.sock.recvfrom(65535)
                    self.relay(datagram, source)
                except socket.timeout:
                    pass
                self.dispatch_due_events()
        finally:
            self.stop()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--devices", type=int, default=3)
    parser.add_argument("--target", default="255.255.255.255")
    parser.add_argument("--report-port", type=int, default=5550)
    parser.add_argument("--cmd-port", type=int, default=6660)
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST)
    parser.add_argument("--patches-dir", help="Patches folder (default: the workspace's patches/)")
    parser.add_argument("--assets-dir", help="Asset slots folder (default: the workspace's assets/)")
    parser.add_argument("--workspace", help="Workspace folder (default: the folder chosen in "
                                            "the dashboard's Settings, else workspace/ in the bopOS folder)")
    parser.add_argument("--host-settings", help=argparse.SUPPRESS)
    parser.add_argument("--bind", default="")
    parser.add_argument("--id-base", type=int, default=1)
    parser.add_argument("--engine-host", default="127.0.0.1")
    parser.add_argument("--engine-port-base", type=int, default=16661)
    parser.add_argument("--engine", help="override the manifest engine")
    parser.add_argument("--engine-command",
                        help="command template with optional {entrypoint}, {port}, {id}")
    parser.add_argument("--pd-bin", default=None,
                        help="Pure Data executable; resolved at run time when omitted")
    parser.add_argument("--audio-backend", choices=("coreaudio", "jack", "none"),
                        default="coreaudio" if sys.platform == "darwin" else "jack")
    parser.add_argument("--no-engine", action="store_true")
    parser.add_argument("--edit", action="store_true",
                        help="launch one patch for editing (PD GUI visible)")
    parser.add_argument("--hb-interval", type=float, default=10.0)
    parser.add_argument("--catchup-secs", type=float, default=1.0)
    parser.add_argument("--stop-timeout", type=float, default=3.0)
    args = parser.parse_args(argv)
    try:
        paths = workspace_paths.resolve(patches_dir=args.patches_dir, assets_dir=args.assets_dir,
                                        workspace=args.workspace, host_settings=args.host_settings,
                                        need=("patches", "assets"))
    except workspace_paths.WorkspaceError as error:
        parser.exit(1, f"audition: {error}\n")
    args.patches_dir, args.assets_dir = paths.patches_dir, paths.assets_dir
    if args.edit:
        args.devices = 1
    if args.devices < 1:
        parser.error("--devices must be at least 1")
    if not 0 <= args.id_base <= 2_147_483_647 - args.devices + 1:
        parser.error("--id-base is outside the int32 device-id range")
    if not 1 <= args.engine_port_base <= 65535 - args.devices + 1:
        parser.error("engine port range exceeds UDP ports")
    if args.hb_interval <= 0 or args.catchup_secs < 0 or args.stop_timeout < 0:
        parser.error("timing values must be non-negative (heartbeat interval positive)")
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        rig = AuditionRig(args)
        signal.signal(signal.SIGINT, lambda _sig, _frame: setattr(rig, "running", False))
        signal.signal(signal.SIGTERM, lambda _sig, _frame: setattr(rig, "running", False))
        rig.run()
    except (OSError, ValueError) as error:
        raise SystemExit(f"audition: {error}") from error


if __name__ == "__main__":
    main()
