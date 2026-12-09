"""Node-side IO control cache and FIFO attribution on the localhost boundary.

The local protocol has no request IDs: keep one scan and one mutation outstanding,
and advance each queue on its terminal reply or after 3 seconds without one.
Timeouts drop the request silently on the wire. Value bundles are not
handled here (the development stream is a separate stitch).
"""
from collections import deque
import copy
import json
import threading
import time

from pyOSC3 import OSCMessage
import io_protocol
import node_protocol

BRIDGE_REPLY_TIMEOUT_SECONDS = 3.0
ANNOUNCEMENT_INTERVAL_SECONDS = 1.0


class IOControl:
    def __init__(self, uid, send_bridge, broadcast_error, timer_factory=None,
                 write_allowed=None, announce=None):
        self.uid = uid
        self.send_bridge = send_bridge
        self.broadcast_error = broadcast_error
        # Unsolicited `/os/io`: announce immediately after a quiet second,
        # otherwise coalesce changes to the latest registry on one timer.
        self.announce = announce or (lambda io: None)
        self.lock = threading.RLock()
        self.io = io_protocol.empty_io()
        self.pending = {'scan': deque(), 'write': deque()}
        self.timeouts = {}
        self.timer_factory = timer_factory or threading.Timer
        self.write_allowed = write_allowed or (lambda: True)
        self.last_announcement = None
        self.announcement_timer = None
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True
            if self.announcement_timer is not None:
                self.announcement_timer.cancel()
                self.announcement_timer = None
            for timer in self.timeouts.values():
                timer.cancel()
            self.timeouts.clear()
            for jobs in self.pending.values():
                jobs.clear()

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.io)

    def refresh(self):
        self.send_bridge('/io/report', [])

    def _announce(self):
        self.last_announcement = time.monotonic()
        try:
            self.announce(copy.deepcopy(self.io))
        except OSError as failure:
            print('IO announcement dropped:', failure)

    def _announce_pending(self):
        with self.lock:
            # A cancelled callback may already be waiting for this lock.
            if self.closed:
                return
            self.announcement_timer = None
            self._announce()

    def _registry_changed(self):
        if self.closed or self.announcement_timer is not None:
            return
        remaining = (0.0 if self.last_announcement is None else
                     self.last_announcement + ANNOUNCEMENT_INTERVAL_SECONDS - time.monotonic())
        if remaining <= 0:
            self._announce()
        else:
            timer = self.timer_factory(remaining, self._announce_pending, args=())
            timer.daemon = True
            self.announcement_timer = timer
            timer.start()

    def _reply(self, kind, job, error=None):
        payload, reply_socket, requester = job
        if kind == 'write' and payload.get('_kind') == 'reinit':
            kind = 'reinit'
        address, values, tags = node_protocol.io_reply(self.uid, kind,
            self.io if kind == 'scan' else payload, error)
        message = OSCMessage(address)
        for value, tag in zip(values, tags):
            message.append(value, tag)
        try:
            reply_socket.sendto(message.getBinary(), (requester, 5550))
        except OSError as failure:
            print('IO admin reply dropped:', failure)

    def request(self, kind, raw, reply_socket, requester):
        payload = None
        if kind == 'reinit':
            payload = {'name': raw if isinstance(raw, str) else 'bridge', '_kind': 'reinit'}
            if not io_protocol.valid_name(raw):
                self._reply(kind, (payload, reply_socket, requester), 'invalid-arguments')
                return
            # Share the write FIFO: /io/error carries only a module name and
            # cannot distinguish simultaneous write and repair requests.
            kind = 'write'
        if kind == 'write' and payload is None:
            payload, error = node_protocol.write_payload(raw)
            if error:
                self._reply(kind, (payload, reply_socket, requester), error)
                return
        with self.lock:
            if kind == 'write' and payload.get('_kind') != 'reinit' and not self.write_allowed():
                self._reply(kind, (payload, reply_socket, requester), 'performance')
                return
            jobs = self.pending[kind]
            jobs.append((payload, reply_socket, requester))
            if len(jobs) == 1:
                self._start(kind)

    def _start(self, kind):
        # A write can have waited behind a bridge request while the mode
        # changed. Never forward it based on its admission-time decision.
        jobs = self.pending[kind]
        while (kind == 'write' and jobs and jobs[0][0].get('_kind') != 'reinit'
               and not self.write_allowed()):
            self._reply(kind, jobs.popleft(), 'performance')
        if not jobs:
            return
        job = self.pending[kind][0]
        payload = job[0]
        timer = self.timer_factory(BRIDGE_REPLY_TIMEOUT_SECONDS, self._expire,
                                   args=(kind, job))
        timer.daemon = True
        self.timeouts[kind] = timer
        timer.start()
        try:
            if kind == 'scan':
                self.send_bridge('/io/scan', [])
            elif payload.get('_kind') == 'reinit':
                self.send_bridge('/io/reinit', [payload['name']])
            else:
                self.send_bridge('/io/' + payload['name'],
                                 [payload['command'], *payload['args']])
        except OSError as failure:
            print('IO bridge send dropped:', failure)

    def recheck_writes(self):
        """Refuse waiting writes; the already-sent head keeps its receipt."""
        with self.lock:
            jobs = self.pending['write']
            if self.write_allowed() or len(jobs) < 2:
                return
            active = jobs.popleft()
            repairs = deque()
            while jobs:
                job = jobs.popleft()
                if job[0].get('_kind') == 'reinit':
                    repairs.append(job)
                else:
                    self._reply('write', job, 'performance')
            jobs.append(active)
            jobs.extend(repairs)

    def _expire(self, kind, job):
        with self.lock:
            # A cancelled callback may already be waiting for the lock. It
            # must not expire the next request after a receipt advances FIFO.
            if self.pending[kind] and self.pending[kind][0] is job:
                self._finish(kind, reply=False)

    def _finish(self, kind, error=None, reply=True):
        timer = self.timeouts.pop(kind, None)
        if timer is not None:
            timer.cancel()
        jobs = self.pending[kind]
        job = jobs.popleft()
        if reply:
            self._reply(kind, job, error)
        if jobs:
            self._start(kind)

    def handle(self, address, args):
        with self.lock:
            if address in ('/io/scanned', '/io/registry') and len(args) == 1:
                try:
                    observed = io_protocol.validate_io(json.loads(args[0]))
                except (ValueError, TypeError):
                    return
                changed, self.io = observed != self.io, observed
                if changed:
                    self._registry_changed()
                if address == '/io/scanned' and self.pending['scan']:
                    self._finish('scan')
            elif address == '/io/written' and len(args) == 2:
                jobs = self.pending['write']
                if jobs and jobs[0][0].get('_kind') != 'reinit' and (args[0], args[1]) == (
                        jobs[0][0]['name'], jobs[0][0]['command']):
                    self._finish('write')
            elif address == '/io/reinitialized' and len(args) == 1:
                jobs = self.pending['write']
                if (jobs and jobs[0][0].get('_kind') == 'reinit'
                        and jobs[0][0]['name'] == args[0]):
                    self._finish('write')
            elif address == '/io/error' and len(args) == 2:
                name, reason = args
                if (not isinstance(name, str) or not isinstance(reason, str)
                        or reason not in io_protocol.ERRORS):
                    return
                # Registry replies are authoritative for module health. A
                # rejected conflicting create is not a fault in the live chip,
                # and a required missing declaration must remain missing.
                try:
                    self.broadcast_error(name, reason)
                except OSError as failure:
                    print('IO error broadcast dropped:', failure)
                jobs = self.pending['write']
                if (jobs and jobs[0][0]['name'] == name
                        and (jobs[0][0].get('_kind') != 'reinit' or reason != 'write-failed')):
                    self._finish('write', reason)
