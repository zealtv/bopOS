"""Bytes the dashboard's distribution file server has sent to each client IP.

The asset-send queue runs several devices at once, each fetching from this
server, and keys what it reads by the device's IP: bytes sent so far (the
progress figure) and when the client last made contact (the stall signal).
Nothing here is broadcast; the queue reads `snapshot`. Asset responses also
register here so a stalled queue job can fence and drain its HTTP work before
releasing capacity. Patch responses use only the counters.

Updates are plain dict writes with no awaits between read and write, so no
lock is needed on the event loop.
"""
import asyncio
import time


class ServedBytes:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._by_ip = {}
        self._blocked = set()
        self._transfers = {}

    def reset(self, ip):
        """Forget what `ip` has been sent, as a new job for it starts."""
        self._by_ip.pop(ip, None)

    def touch(self, ip):
        """Note contact from `ip` (a manifest request) without adding bytes."""
        entry = self._by_ip.setdefault(ip, [0, None])
        entry[1] = self.clock()

    def add(self, ip, count):
        entry = self._by_ip.setdefault(ip, [0, None])
        entry[0] += count
        entry[1] = self.clock()

    def snapshot(self, ip):
        """`{bytes, last_at}`; `last_at` is on `clock`, None before any contact."""
        entry = self._by_ip.get(ip)
        if entry is None:
            return {"bytes": 0, "last_at": None}
        return {"bytes": entry[0], "last_at": entry[1]}

    def allowed(self, ip):
        return ip not in self._blocked

    def open(self, ip):
        """Admit a new fetch only after old responses have drained."""
        if self.busy(ip):
            return False
        self._blocked.discard(ip)
        return True

    def block(self, ip):
        """Fence future asset requests and interrupt existing responses."""
        if ip in self._blocked:
            return  # let the first cancellation finish closing its response
        self._blocked.add(ip)
        for task in tuple(self._transfers.get(ip, ())):
            task.cancel()

    def busy(self, ip):
        return bool(self._transfers.get(ip))

    async def transfer(self, ip, serve):
        if not self.allowed(ip):
            return
        task = asyncio.create_task(serve())
        self._transfers.setdefault(ip, set()).add(task)
        try:
            await task
        except asyncio.CancelledError:
            if self.allowed(ip):
                raise
        finally:
            self._transfers[ip].discard(task)
