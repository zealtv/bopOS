"""Runtime-only geometry last sent through the execution relay.

This observes the node's point grammar without owning authoring or sending.
Editor scratch is kept apart from installation points. Times are host wall
seconds for browser display only; they never enter an OSC datagram.
"""
import time

from python import pointfield

# Nodes route only /pt; the input port rewrites /point before it gets here.
ADDRESSES = {'/pt', '/pt/clear'}
QUIET_SECONDS = 2.0


class ObservedPoints:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.points = {}
        self.editor_points = {}
        self.last_message = None
        self.ignored = 0
        self.dirty = False
        # The driver is whoever last sent a point message (Seats, Show, the
        # Monitor's Send tab or Input); Patch Edit's scratch sends never take it. `since` is when
        # this driver's run began; the run restarts when the source or the
        # sender changes. Silence is measured on a monotonic clock.
        self.driver = None
        self.since = None
        self._heard = None
        self._reported = (False, False)

    def observe(self, address, args, source, sender, sent_at):
        if address not in ADDRESSES:
            return
        if source != 'editor':
            run = self.driver and (self.driver['source'], self.driver['sender'])
            if run != (source, sender):
                self.since = sent_at
            self.driver = {'source': source, 'sender': sender, 'sent_at': sent_at}
            self._heard = self.clock()
        parts = ['pt', 'clear'] if address == '/pt/clear' else ['pt']
        parsed = pointfield.parse_wire(parts, args)
        self.last_message = {'source': source, 'sender': sender, 'sent_at': sent_at}
        self.dirty = True
        if parsed is None:
            self.ignored += 1
            return
        target = self.editor_points if source == 'editor' else self.points
        kind, payload = parsed

        def row(point_id, values):
            x, y, radius, falloff = values
            return {'id': point_id, 'x': x, 'y': y, 'r': radius,
                    'falloff': falloff, **self.last_message}

        if kind == 'frame':
            replacement = {str(key): row(key, values) for key, values in payload.items()}
            target.clear()
            target.update(replacement)
        elif kind == 'set':
            point_id, values = payload
            target[str(point_id)] = row(point_id, values)
        else:
            target.pop(str(payload), None)

    def driver_source(self):
        return self.driver['source'] if self.driver else 'seats'

    def seats_drives(self):
        return self.driver_source() == 'seats'

    def live(self):
        """True while the driver sent a point message within the last 2 s."""
        return self._heard is not None and self.clock() - self._heard < QUIET_SECONDS

    def can_take_over(self):
        """Seats may take the points back once an outside sender has been quiet
        for 2 s, or at once when the last sender was a Show step or the Monitor's
        Send tab (neither streams, so there is nothing to wait out)."""
        if self.seats_drives():
            return False
        return self.driver['source'] in ('show', 'monitor') or not self.live()

    def snapshot(self):
        # Rows are replaced, never mutated; a shallow copy retains a whole frame.
        # Reading the state doesn't report it: only take_update does, so a
        # browser's connect burst can't swallow the quiet update for the others.
        live, can_take_over = self.live(), self.can_take_over()
        return {'points': dict(self.points), 'editor_points': dict(self.editor_points),
                'last_message': self.last_message, 'ignored': self.ignored,
                'driver': dict(self.driver) if self.driver else None,
                'since': self.since, 'live': live, 'can_take_over': can_take_over}

    def take_update(self):
        # A silence timeout changes what the browser shows, so it counts as news.
        if not self.dirty and self._reported != (self.live(), self.can_take_over()):
            self.dirty = True
        if not self.dirty:
            return None
        self.dirty = False
        snapshot = self.snapshot()
        self._reported = (snapshot['live'], snapshot['can_take_over'])
        return snapshot
