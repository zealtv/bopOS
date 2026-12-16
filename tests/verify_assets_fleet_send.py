#!/usr/bin/env python3
"""Assets tab: send a slot to All devices or one, through the host's queue.

A real dashboard and simfleet on private ports. The simulated fetches finish
on a timer and never touch the file server, so the journey stands in for a
device's download: it GETs a file from the dashboard while a job runs, and the
host counts those bytes under 127.0.0.1 (the address every simulated device
reports from).

Checks: All chip and fleet summary; one device at a time (concurrency 1); a
current device skipped; the per-device bar moves with served bytes; a failed
device retried; Cancel remaining; the devices-at-once setting; the 390 px
layout; no page errors.
"""
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root

import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import sync_playwright

sys.dont_write_bytecode = True
HERE = os.path.realpath(os.path.dirname(__file__))
REPO = HERE
while not os.path.isfile(os.path.join(REPO, "tools", "simfleet.py")):
    parent = os.path.dirname(REPO)
    if parent == REPO:
        raise SystemExit("cannot locate bopOS repository")
    REPO = parent

FAILURES = []
RESERVED = set()
UIDS = [f"02:53:49:4d:00:0{n}" for n in range(1, 6)]   # sim1..sim5; sim5 has no seat
SLOT, SECOND = "media-a", "second"
FILES = {"a.bin": 2_000_000, "b.bin": 1_500_000, "c.bin": 500_000}


def check(label, condition, detail=""):
    print("[{}] {}{}".format("PASS" if condition else "FAIL", label,
                             " -- " + str(detail) if detail and not condition else ""), flush=True)
    if not condition:
        FAILURES.append(label)


def free_port(kind):
    for _attempt in range(256):
        port = random.SystemRandom().randrange(20000, 60000)
        if (kind, port) in RESERVED:
            continue
        probe = socket.socket(socket.AF_INET, kind)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            probe.close()
            continue
        probe.close()
        RESERVED.add((kind, port))
        return port
    raise RuntimeError("could not reserve a local port")


def stop(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def wait_http(url, process):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("dashboard exited before serving HTTP")
        try:
            urllib.request.urlopen(url, timeout=.5).close()
            return
        except OSError:
            time.sleep(.1)
    raise RuntimeError("dashboard did not serve HTTP")


def write_slot(assets, name):
    folder = os.path.join(assets, name)
    os.makedirs(folder, exist_ok=True)
    for file_name, size in FILES.items():
        with open(os.path.join(folder, file_name), "wb") as target:
            target.write(os.urandom(size))


def queue(page):
    return page.evaluate("() => assetQueue")


def wait_queue(page, predicate_js, timeout=40):
    """Poll a page predicate on the queue; bounded, never hangs the journey."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if page.evaluate(predicate_js):
            return True
        time.sleep(.1)
    return False


def states(page):
    return {job["uid"]: job["state"] for job in queue(page)["jobs"]}


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-assets-fleet-") as temp:
        state_path = str(project_path(temp))
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
        os.makedirs(assets)
        os.makedirs(patches)
        write_slot(assets, SLOT)
        write_slot(assets, SECOND)
        seats = {str(n + 1): {"id": n + 1, "name": f"Seat {n + 1}", "positions": [[n + 1, 1]],
                              "params": {}, "bound": UIDS[n]} for n in range(4)}
        with open(state_path, "w", encoding="utf-8") as target:
            json.dump({"schema": 1, "name": "Assets fleet send rig", "seats": seats}, target)

        http_port = free_port(socket.SOCK_STREAM)
        listen_port = free_port(socket.SOCK_DGRAM)
        send_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        server_log = open(os.path.join(temp, "server.log"), "w", encoding="utf-8")
        fleet_log = open(os.path.join(temp, "fleet.log"), "w", encoding="utf-8")
        server = fleet = None
        try:
            server = launch_dashboard([
                sys.executable, os.path.join(REPO, "dashboard", "server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(listen_port), "--send-port", str(send_port),
                "--osc-target", "127.0.0.1", "--data-dir", data_root(state_path),
                "--assets-dir", assets, "--patches-dir", patches,
                "--public-url", base_url,
            ], cwd=REPO, stdout=server_log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            fleet = subprocess.Popen([
                sys.executable, os.path.join(REPO, "tools", "simfleet.py"),
                "--devices", "5", "--target", "127.0.0.1",
                "--report-port", str(listen_port), "--cmd-port", str(send_port),
                "--hb-interval", "0.2", "--fetch-seconds", "2.0",
                "--assets-dir", assets, "--patches-dir", patches,
                "--fail-fetch", "sim3",
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 1400})
                page_errors, dialogs = [], []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.accept()))
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online", state="attached")
                page.wait_for_function(
                    "uids => uids.every(uid => installation.devices?.[uid]?.online)",
                    arg=UIDS)
                page.wait_for_function(
                    "uids => uids.every(uid => Array.isArray(installation.devices?.[uid]?.assets))",
                    arg=UIDS[:4], timeout=15000)
                page.click("#tab-button-assets")
                page.wait_for_selector("#tab-assets:not([hidden]) #asset-catalog [data-slot]")

                # --- All chip, fleet summary -----------------------------------
                picker = "#asset-target-host"
                all_chip = page.locator(f'{picker} [data-target-toggle="all"]')
                check("the picker offers an All chip counting the eligible devices",
                      all_chip.inner_text().strip() == "All · 4 devices", all_chip.inner_text())
                check("All is chosen by default",
                      all_chip.get_attribute("aria-pressed") == "true")
                check("an unassigned device stays listed but disabled, with its reason",
                      page.locator(f'{picker} [data-target-toggle="{UIDS[4]}"]').is_disabled()
                      and "unassigned" in page.locator(
                          f'{picker} [data-target-toggle="{UIDS[4]}"]').inner_text())
                row = f'#asset-catalog [data-slot="{SLOT}"]'
                check("the catalog row summarises the fleet",
                      "4 absent" in page.locator(f"{row} .asset-fleet-summary").inner_text())
                check("the action counts the devices that aren't current",
                      page.locator(f"{row} [data-asset-action]").inner_text() == "Send to 4")
                check("All offers no Remove", page.locator(f'{row} [data-asset-action="remove"]').count() == 0)

                # --- one device first, through the same queue -------------------
                page.click(f'{picker} [data-target-toggle="{UIDS[0]}"]')
                page.wait_for_selector(f'{row} [data-asset-action="send"]')
                page.click(f'{row} [data-asset-action="send"]')
                check("a single-device send is a job in the queue",
                      wait_queue(page, "() => assetQueue.jobs.length === 1"))
                check("it finishes done and the device reports the slot current",
                      wait_queue(page, "() => assetQueue.finished && assetQueue.jobs[0].state === 'done'")
                      and wait_queue(page, """() => {
                          const d = installation.devices['%s'];
                          const host = distribution.assets.find(a => a.name === '%s');
                          return d.assets.some(a => a.name === '%s' && a.fingerprint === host.fingerprint);
                      }""" % (UIDS[0], SLOT, SLOT)))
                detail = page.inner_text("#asset-send-jobs .asset-job .asset-job-detail") \
                    if page.query_selector("#asset-send-jobs .asset-job .asset-job-detail") else ""
                check("the finished row shows how its time split",
                      " sending, " in detail and detail.endswith(" checking"), detail)
                page.click("#asset-dismiss-queue")
                check("Dismiss clears the finished queue",
                      wait_queue(page, "() => assetQueue.jobs.length === 0"))

                # --- All, one at a time, current skipped, bar moves, failure -----
                page.click(f'{picker} [data-target-toggle="all"]')
                page.wait_for_function(
                    "slot => document.querySelector(`#asset-catalog [data-slot=\"${slot}\"] .asset-fleet-summary`)"
                    "?.innerText.includes('1 current')", arg=SLOT)
                check("one device now reads current in the fleet summary",
                      "1 current · 3 absent" in page.locator(f"{row} .asset-fleet-summary").inner_text())
                check("the action counts only the devices that aren't current",
                      page.locator(f"{row} [data-asset-action]").inner_text() == "Send to 3")
                page.click(f'{row} [data-asset-action="send-all"]')
                check("Send to 3 puts every eligible device in the queue",
                      wait_queue(page, "() => assetQueue.jobs.length === 4"))

                seen_running, max_running, max_rows_fetching = set(), 0, 0
                bar_moved, shot_taken, downloaded = False, False, False
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    current = queue(page)
                    running = [job for job in current["jobs"] if job["state"] == "running"]
                    max_running = max(max_running, len(running))
                    max_rows_fetching = max(max_rows_fetching, page.locator(
                        '#asset-send-jobs .asset-job[data-state="fetching"]').count())
                    seen_running.update(job["uid"] for job in running)
                    if running and not downloaded:
                        # stand in for the device's download of two files
                        for name in ("a.bin", "b.bin"):
                            urllib.request.urlopen(f"{base_url}/assets/{SLOT}/{name}", timeout=5).read()
                        downloaded = True
                    if running and running[0]["bytes_sent"] > 0 and not bar_moved:
                        job = running[0]
                        bar_moved = (job["bytes_total"] == sum(FILES.values())
                                     and page.wait_for_function(
                                         "id => Number(document.querySelector(`.asset-job[data-job=\"${id}\"] "
                                         ".asset-bar`)?.getAttribute('aria-valuenow')) > 0", arg=job["id"],
                                         timeout=3000) is not None)
                    if current["finished"]:
                        break
                    time.sleep(.1)
                final = {job["uid"]: job for job in queue(page)["jobs"]}
                check("only one device fetches at a time", 0 < max_running <= 1 and max_rows_fetching <= 1,
                      f"{max_running}/{max_rows_fetching}")
                check("a current device is skipped, not sent again",
                      final[UIDS[0]]["state"] == "skipped" and final[UIDS[0]]["reason"] == "already current")
                check("the per-device bar moves with the bytes the host served", bar_moved)
                check("an absent slot gives an exact total", final[UIDS[1]]["bytes_total"] == sum(FILES.values()))
                check("the other devices finish done", final[UIDS[1]]["state"] == "done"
                      and final[UIDS[3]]["state"] == "done", str(states(page)))
                check("a device that errors fails with its reason and the queue moves on",
                      final[UIDS[2]]["state"] == "failed" and bool(final[UIDS[2]]["error"]))
                check("the overall bar reads every device finished",
                      page.locator("#asset-send-overall").get_attribute("aria-valuenow") == "100")
                failed_row = f'#asset-send-jobs .asset-job[data-uid="{UIDS[2]}"]'
                check("the failed row offers Retry", page.locator(f"{failed_row} [data-asset-job-retry]").count() == 1)
                page.set_viewport_size({"width": 390, "height": 1400})
                time.sleep(.3)
                layout = page.evaluate("""() => {
                    const rows = [...document.querySelectorAll('#asset-send-jobs .asset-job')];
                    return {
                        rows: rows.length,
                        overflow: document.documentElement.scrollWidth > innerWidth,
                        stacked: rows.every(row => {
                            const name = row.querySelector('.asset-job-name').getBoundingClientRect(),
                                  chip = row.querySelector('.asset-state').getBoundingClientRect(),
                                  bar = row.querySelector('.asset-bar').getBoundingClientRect();
                            return Math.abs(name.top - chip.top) < 12 && bar.top >= name.bottom - 1;
                        }),
                    };
                }""")
                check("at 390 px each row stacks: name and state on one line, the bar below",
                      layout["rows"] == 4 and layout["stacked"] and not layout["overflow"], str(layout))
                page.set_viewport_size({"width": 1280, "height": 1400})

                # --- retry ---------------------------------------------------------
                before = final[UIDS[2]]["id"]
                page.click(f"{failed_row} [data-asset-job-retry]")
                check("Retry puts the failed device back at the end of the queue",
                      wait_queue(page, "ids => assetQueue.jobs.some(j => j.uid === '%s' && j.id > %d)"
                                 % (UIDS[2], before)))
                check("the retried job runs again (and this simulated box fails it again)",
                      wait_queue(page, "() => assetQueue.finished && assetQueue.jobs.length === 4 && "
                                 "assetQueue.jobs.find(j => j.uid === '%s').state === 'failed'" % UIDS[2]))
                page.click("#asset-dismiss-queue")

                # --- cancel remaining ------------------------------------------------
                second = f'#asset-catalog [data-slot="{SECOND}"]'
                page.click(f'{second} [data-asset-action="send-all"]')
                check("a second slot queues for every device",
                      wait_queue(page, "() => assetQueue.jobs.length === 4"))
                check("the first device starts", wait_queue(
                    page, "() => assetQueue.jobs.some(j => j.state === 'running')"))
                page.click("#asset-cancel-remaining")
                check("Cancel remaining drops the waiting devices",
                      wait_queue(page, "() => assetQueue.jobs.length === 1"))
                check("the running device finishes anyway",
                      wait_queue(page, "() => assetQueue.finished && assetQueue.jobs[0].state === 'done'"))
                page.click("#asset-dismiss-queue")

                # --- devices at once ----------------------------------------------------
                page.select_option("#asset-send-concurrency", "2")
                check("devices at once is a host setting the queue reports",
                      wait_queue(page, "() => assetQueue.concurrency === 2"
                                 " && installation.asset_send_concurrency === 2"))
                page.reload()
                page.wait_for_selector("#ws-status.online", state="attached")
                page.click("#tab-button-assets")
                page.wait_for_function("() => document.querySelector('#asset-send-concurrency').value === '2'")
                check("it survives a reload", True)
                page.select_option("#asset-send-concurrency", "1")
                check("and goes back to one",
                      wait_queue(page, "() => assetQueue.concurrency === 1"))

                check("no page errors", page_errors == [], "; ".join(page_errors))
                check("no confirmation was asked for a slot no patch declares", dialogs == [], str(dialogs))
                browser.close()
        except BaseException:
            server_log.flush()
            with open(os.path.join(temp, "server.log"), encoding="utf-8") as shown:
                print("--- dashboard log (tail) ---\n" + "".join(shown.readlines()[-25:]), flush=True)
            raise
        finally:
            stop(fleet)
            stop(server)
            server_log.close()
            fleet_log.close()
    if FAILURES:
        print("\nFAILED: " + "; ".join(FAILURES))
        sys.exit(1)
    print("\nAssets fleet send journey passed")


if __name__ == "__main__":
    main()
