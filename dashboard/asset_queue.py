"""The queue that sends asset slots to devices, a few at a time.

Jobs are (device, slot). Up to `concurrency()` run at once, never two on one
device. Each running job rides the existing /os/fetch -> /os/fetched path
(`osc.fetch`); the queue only decides when to start one, follows the device's
`fetch[slot]` phase, and reads `ServedBytes` (counted by client IP) for the
progress figure and the stall signal. There is no wire change. Each running
job also splits its time into seconds with bytes flowing (a response open or
bytes added since the last tick) and seconds quiet (the device checking
files), shown on the row and logged when the job ends.

A dashboard restart loses the queue. Rows fall back to the observed inventory.
"""
import asyncio
import logging
import time
import urllib.parse

log = logging.getLogger("bopos.dashboard")

# Base silence allowance, extended below for the node's file checking.
STALL_SECONDS = 120
# Node file checking makes no request and also happens between downloads and
# after the last byte. Allow 60 s/GB for every quiet interval, including slow
# storage while the audio engine is running.
HASH_SECONDS_PER_GB = 60
TICK_SECONDS = 1.0
MIN_CONCURRENCY, MAX_CONCURRENCY, DEFAULT_CONCURRENCY = 1, 4, 1

TERMINAL = ("done", "failed", "skipped")
PUBLIC_FIELDS = ("id", "uid", "slot", "state", "bytes_sent", "bytes_total",
                 "error", "reason", "flowing_s", "quiet_s")


def clean_concurrency(value):
    if isinstance(value, bool):
        return DEFAULT_CONCURRENCY
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_CONCURRENCY
    return min(max(value, MIN_CONCURRENCY), MAX_CONCURRENCY)


class AssetQueue:
    """
    state        has `.devices` (uid -> device dict)
    osc          has `fetch(uid, uri, slot, fingerprint)` and `fetch_matches`
    served       a ServedBytes
    publish      async callable taking the snapshot, called when it changed
    eligibility  `uid -> None | reason`: why the device can't be sent to now
    concurrency  `() -> int`, read every tick
    clock        the same clock `served` was built with
    """

    def __init__(self, state, osc, served, publish, eligibility,
                 concurrency=lambda: DEFAULT_CONCURRENCY, clock=time.monotonic):
        self.state, self.osc, self.served = state, osc, served
        self.publish, self.eligibility = publish, eligibility
        self.concurrency, self.clock = concurrency, clock
        self.jobs = []
        self._next_id = 0
        self._dirty = False
        self._wake = None
        self.osc.asset_fetch_active = self._fetch_active

    # -- what the browser sees ------------------------------------------------

    def snapshot(self):
        active = any(job["state"] not in TERMINAL for job in self.jobs)
        return {"jobs": [{key: job.get(key) for key in PUBLIC_FIELDS}
                         for job in self.jobs],
                "running": active,
                "finished": bool(self.jobs) and not active,
                "concurrency": clean_concurrency(self.concurrency())}

    # -- operator actions -----------------------------------------------------

    def enqueue(self, uids, item, base_urls):
        """Append a job per device for catalog `item`; return how many were added.

        A device that already has this slot waiting or running isn't added
        twice. Appending to a finished queue starts a fresh one.
        """
        if self.jobs and all(job["state"] in TERMINAL for job in self.jobs):
            self.jobs = []
        added = 0
        for uid in uids:
            if any(job["uid"] == uid and job["slot"] == item["name"]
                   and job["state"] not in TERMINAL for job in self.jobs):
                continue
            self.jobs.append(self._new_job(uid, item, base_urls[uid]))
            added += 1
        self._changed()
        return added

    def cancel_remaining(self):
        """Drop waiting jobs. A running job finishes: the node can't cancel."""
        self.jobs = [job for job in self.jobs if job["state"] != "waiting"]
        self._changed()

    def retry(self, job_id, base_url=None):
        """Put a failed job back at the end of the queue."""
        job = next((j for j in self.jobs if j["id"] == job_id), None)
        if job is None or job["state"] != "failed":
            return False
        self.jobs.remove(job)
        item = {"name": job["slot"], "fingerprint": job["fingerprint"],
                "bytes": job["slot_bytes"]}
        self.jobs.append(self._new_job(job["uid"], item, base_url or job["base_url"]))
        self._changed()
        return True

    def dismiss(self):
        """Clear a finished queue; refuse while any job is waiting or running."""
        if any(job["state"] not in TERMINAL for job in self.jobs):
            return False
        self.jobs = []
        self._changed()
        return True

    def would_send(self, uid, slot, fingerprint):
        """Whether a job for this device would actually transfer: it isn't current."""
        return not self._is_current(self.state.devices.get(uid) or {}, slot, fingerprint)

    def _new_job(self, uid, item, base_url):
        self._next_id += 1
        return {"id": self._next_id, "uid": uid, "slot": item["name"],
                "state": "waiting", "bytes_sent": 0, "bytes_total": None,
                "error": None, "reason": None, "fingerprint": item["fingerprint"],
                "slot_bytes": item.get("bytes"), "base_url": base_url,
                "started": False, "flowing_s": None, "quiet_s": None}

    # -- the loop -------------------------------------------------------------

    def nudge(self):
        if self._wake is not None:
            self._wake.set()

    async def run(self):
        self._wake = asyncio.Event()
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), TICK_SECONDS)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("asset queue tick failed")

    async def tick(self):
        now = self.clock()
        for job in self.jobs:
            if job["state"] == "running":
                self._follow(job, now)
            elif job["state"] == "failed":
                self._late_ok(job)
        self._start_waiting(now)
        if self._dirty:
            self._dirty = False
            await self.publish(self.snapshot())

    def _changed(self):
        self._dirty = True
        self.nudge()

    def _set(self, job, **fields):
        if any(job.get(key) != value for key, value in fields.items()):
            job.update(fields)
            self._dirty = True

    # -- following a running job ---------------------------------------------

    def _fetch_active(self, uid, serial):
        return any(j["uid"] == uid and j.get("serial") == serial
                   and j["state"] == "running" for j in self.jobs)

    def _follow(self, job, now):
        device = self.state.devices.get(job["uid"]) or {}
        ip = job["ip"]
        if job.get("draining"):
            return self._fail(job, job["error"])
        phase = (device.get("fetch") or {}).get(job["slot"])
        snap = self.served.snapshot(ip)
        total = job["bytes_total"]
        sent = min(snap["bytes"], total) if total else snap["bytes"]
        self._time(job, now, snap["bytes"], ip)
        self._set(job, bytes_sent=sent)
        if self._success(job, device):
            if self.served.busy(ip):
                self.served.block(ip)
                return  # retain capacity until the certified job's responses drain
            self._set(job, state="done")
            return self._log_end(job)
        if phase == "err":
            return self._fail(job, "The device reported an error.")
        # Heartbeat loss and OSC timeout do not cancel HTTP. Bytes remain the
        # liveness signal, even while the device is marked offline.
        if phase != job.get("phase"):
            job["phase"], job["activity_at"] = phase, now
        last = max(job["activity_at"], snap["last_at"] or 0)
        allowance = (STALL_SECONDS
                     + HASH_SECONDS_PER_GB * (job["slot_bytes"] or 0) / 1e9)
        if now - last > allowance:
            error = f"No data for {allowance:g} seconds (including file checking)."
            if not device.get("online"):
                error = "The device went offline. " + error
            self._fail(job, error)

    def _fail(self, job, error):
        if job["started"]:
            self.served.block(job["ip"])
            if self.served.busy(job["ip"]):
                self._set(job, draining=True, error=error)
                return
            retire = getattr(self.osc, "retire_asset_fetch", None)
            if retire:
                retire(job["uid"], job["slot"])
        self._set(job, state="failed", error=error)
        if job["started"]:
            self._log_end(job)

    def _time(self, job, now, served, ip):
        """Add the time since the last tick to flowing or quiet seconds."""
        elapsed = max(0.0, now - job["timed_at"])
        flowing = served > job["timed_bytes"] or self.served.busy(ip)
        job["timed_at"], job["timed_bytes"] = now, served
        job["_flow" if flowing else "_quiet"] += elapsed
        self._set(job, flowing_s=int(job["_flow"]), quiet_s=int(job["_quiet"]))

    @staticmethod
    def _log_end(job):
        log.info("asset send %s: %s to %s, %d bytes, %ss flowing, %ss quiet",
                 job["state"], job["slot"], job["uid"], job["bytes_sent"],
                 job["flowing_s"], job["quiet_s"])

    def _success(self, job, device):
        # A phase alone can belong to another generation. Normal receipts
        # certify both their serial and requested fingerprint in distribution.
        # Inventory alone cannot finish work: it might predate this fetch.
        receipt = ((device.get("fetch") or {}).get(job["slot"]) == "ok"
                   and (device.get("distribution") or {}).get(job["slot"])
                   == job["fingerprint"]
                   and (device.get("fetch_serial") or {}).get(job["slot"])
                   == job.get("serial"))
        return receipt

    def _late_ok(self, job):
        """A device finishing after the queue gave up on it turns the job done."""
        if not job["started"]:
            return
        later = any(other is not job and other["uid"] == job["uid"]
                    and other["slot"] == job["slot"] and other["id"] > job["id"]
                    for other in self.jobs)
        device = self.state.devices.get(job["uid"]) or {}
        if not later and self._success(job, device):
            self._set(job, state="done", error=None)

    # -- starting jobs ----------------------------------------------------------

    @staticmethod
    def _installed(device, slot):
        inventory = device.get("assets")
        if not isinstance(inventory, list):
            return None, False
        return next((a for a in inventory if a.get("name") == slot), None), True

    def _is_current(self, device, slot, fingerprint):
        installed, _ = self._installed(device, slot)
        return bool(installed and fingerprint
                    and installed.get("fingerprint") == fingerprint)

    def _start_waiting(self, now):
        running = {job["uid"] for job in self.jobs if job["state"] == "running"}
        room = clean_concurrency(self.concurrency()) - len(running)
        for job in self.jobs:
            if room <= 0:
                break
            if job["state"] != "waiting" or job["uid"] in running:
                continue
            device = self.state.devices.get(job["uid"]) or {}
            why = self.eligibility(job["uid"])
            if why:
                self._set(job, state="skipped", reason=why)
                continue
            if self._is_current(device, job["slot"], job["fingerprint"]):
                self._set(job, state="skipped", reason="already current")
                continue
            if self._launch(job, device, now):
                running.add(job["uid"])
                room -= 1

    def _launch(self, job, device, now):
        installed, known = self._installed(device, job["slot"])
        # an exact percentage only when nothing of the slot is on the device
        total = job["slot_bytes"] if known and installed is None else None
        ip = device.get("ip")
        if not ip:
            self._fail(job, "The device has no IP address.")
            return False
        if self.served.busy(ip):
            self._fail(job, "Previous HTTP response is still draining.")
            return False
        uri = (f"{job['base_url']}/assets/"
               f"{urllib.parse.quote(job['slot'], safe='')}/.manifest.json")
        started = self.osc.fetch(job["uid"], uri, job["slot"], job["fingerprint"])
        if started is False and self.osc.fetch_matches(
                job["uid"], job["slot"], job["fingerprint"]):
            started = True   # the same bytes are already on their way
        if not started:
            self._fail(job, "An earlier fetch on this device is unresolved. "
                       "Restart the dashboard before retrying."
                       if started is False else "Could not start the transfer.")
            return False
        self.served.open(ip)
        self.served.reset(ip)
        records = getattr(self.osc, "fetch_pending", {}).get(job["slot"], ())
        record = next((r for r in reversed(records) if r["uid"] == job["uid"]), {})
        self._set(job, state="running", bytes_total=total, bytes_sent=0,
                  started=True, phase="sent", activity_at=now, ip=ip,
                  serial=record.get("serial"), flowing_s=0, quiet_s=0)
        job.update(timed_at=now, timed_bytes=0, _flow=0.0, _quiet=0.0)
        return True
