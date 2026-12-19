#!/usr/bin/env python3
"""Seats and Devices: fleet traffic doesn't take focus or a seat-name edit away.

Every device message re-renders the whole dashboard, many times a second
with a fleet online. The Seats list, the Device roster and the Seat panel
rebuilt their markup each time without giving focus back, so a seat name
typed into the Seats list was lost at the next heartbeat (the input was
replaced and focus fell to the page), and a keyboard user's place in either
roster or on a Seat panel button was dropped (found 2026-12-19).

A real dashboard and simfleet on private ports, every seat bound to a box.
Checks: a seat name typed over several heartbeats keeps focus and reaches
the host; Enter ends the edit, so the list (held while the name has focus)
shows the next change to another seat; focus stays on a Seats list row, a
Device roster row and a Seat panel button across renders; with the fleet
quiet, clearing a default "Seat N" name puts "Seat N" back in the box; no
page errors.
"""
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root

import json
import os
import socket
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

sys.dont_write_bytecode = True
HERE = os.path.realpath(os.path.dirname(__file__))
REPO = HERE
while not os.path.isfile(os.path.join(REPO, "tools", "simfleet.py")):
    parent = os.path.dirname(REPO)
    if parent == REPO:
        raise SystemExit("cannot locate bopOS repository")
    REPO = parent
sys.path.insert(0, HERE)
from verify_assets_fleet_send import free_port, stop, wait_http  # noqa: E402

FAILURES = []
DEVICES = 6
UIDS = [f"02:53:49:4d:00:{n:02x}" for n in range(1, DEVICES + 1)]
NEW_NAME = "Renamed three"


def check(label, condition, detail=""):
    print("[{}] {}{}".format("PASS" if condition else "FAIL", label,
                             " -- " + str(detail) if detail and not condition else ""), flush=True)
    if not condition:
        FAILURES.append(label)


def renders_seen(page, seconds):
    """Count full renders over a bounded window, to prove traffic was flowing."""
    return page.evaluate("""(ms) => new Promise(done => {
      let n = 0; const original = window.render;
      window.render = (...args) => { n++; return original(...args); };
      setTimeout(() => { window.render = original; done(n); }, ms);
    })""", int(seconds * 1000))


def focus_held(page, label, selector):
    """Focus `selector` as Tab would, let renders run, check focus is on its replacement."""
    page.evaluate("s => document.querySelector(s).focus()", selector)
    renders = renders_seen(page, 1.5)
    held = page.evaluate("s => document.activeElement === document.querySelector(s)", selector)
    now = page.evaluate("() => { const e = document.activeElement; return e.tagName + (e.id ? '#' + e.id : ''); }")
    check(f"{label}: focus held across {renders} renders", held and renders >= 3, now)


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-roster-focus-") as temp:
        state_path = str(project_path(temp))
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
        os.makedirs(assets)
        os.makedirs(patches)
        seats = {str(n + 1): {"id": n + 1, "name": f"Seat {n + 1}", "positions": [[n + 1, 1]],
                              "params": {}, "bound": uid} for n, uid in enumerate(UIDS)}
        with open(state_path, "w", encoding="utf-8") as target:
            json.dump({"schema": 1, "name": "Roster focus rig", "seats": seats}, target)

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
                "--stream-port", str(free_port(socket.SOCK_DGRAM)),
                "--osc-target", "127.0.0.1", "--data-dir", data_root(state_path),
                "--assets-dir", assets, "--patches-dir", patches,
            ], cwd=REPO, stdout=server_log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            fleet = subprocess.Popen([
                sys.executable, os.path.join(REPO, "tools", "simfleet.py"),
                "--devices", str(DEVICES), "--target", "127.0.0.1",
                "--report-port", str(listen_port), "--cmd-port", str(send_port),
                "--hb-interval", "0.3", "--boot-secs", "1",
                "--assets-dir", assets, "--patches-dir", patches,
                "--state-dir", os.path.join(temp, "fleet-state"),
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.set_default_timeout(20000)
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(base_url + "#seats")
                page.wait_for_selector("#ws-status.online", state="attached")
                page.wait_for_function("uids => uids.every(uid => installation.devices?.[uid]?.online)", arg=UIDS)
                page.wait_for_selector("#initial-loading", state="hidden")

                # 1. Type a seat name in the Seats list while heartbeats arrive.
                name_input = '#assigned .seat-row[data-seat-id="3"] input[data-seat-name]'
                page.click(name_input, click_count=3)
                page.keyboard.type(NEW_NAME, delay=120)   # ~1.6 s of heartbeats
                check("the seat-name input keeps focus while the fleet reports",
                      page.evaluate("s => document.activeElement === document.querySelector(s)", name_input),
                      page.evaluate("() => document.activeElement.tagName"))
                page.keyboard.press("Enter")
                try:
                    page.wait_for_function("name => installation.seats['3']?.name === name", arg=NEW_NAME, timeout=5000)
                    stored = True
                except PlaywrightTimeout:
                    stored = False
                check("the typed name reaches the host", stored,
                      page.evaluate("() => installation.seats['3']?.name"))
                check("Enter ends the edit: focus leaves the seat-name input",
                      not page.evaluate("s => document.activeElement === document.querySelector(s)", name_input))
                # Another client renames Seat 1: the list must not stay held.
                page.evaluate("() => ws.send('update_seat', {id: 1, name: 'Elsewhere'})")
                try:
                    page.wait_for_function(
                        "() => document.querySelector('#assigned .seat-row[data-seat-id=\"1\"] input[data-seat-name]')"
                        "?.value === 'Elsewhere'", timeout=5000)
                    caught_up = True
                except PlaywrightTimeout:
                    caught_up = False
                check("after Enter the Seats list shows another seat's change", caught_up)
                page.evaluate("() => document.activeElement.blur()")

                # 2. Keyboard focus on a Seats list row, and on a Seat panel button.
                focus_held(page, "a Seats list row", '#assigned .seat-row[data-seat-id="2"]')
                page.evaluate("() => selectSeat(2, 'list')")
                page.wait_for_selector("#seat-rename", state="attached")
                focus_held(page, "a Seat panel button", "#seat-rename")

                # 3. Keyboard focus on a Device roster row.
                page.evaluate("() => activateTab('devices')")
                page.wait_for_selector(f'#device-roster .device-row[data-uid="{UIDS[1]}"]')
                focus_held(page, "a Device roster row", f'#device-roster .device-row[data-uid="{UIDS[1]}"]')

                # 4. With the fleet quiet (no heartbeat changes the list's
                # markup), clear a default name: the box shows "Seat 4" again.
                page.evaluate("() => activateTab('seats')")
                stop(fleet)
                fleet = None
                time.sleep(2.0)   # the last heartbeat pulses end
                # Draw the quiet list, so the redraw on blur would change nothing.
                page.evaluate("() => render()")
                seat_four = '#assigned .seat-row[data-seat-id="4"] input[data-seat-name]'
                page.fill(seat_four, "")
                page.keyboard.press("Enter")
                try:
                    page.wait_for_function("() => installation.seats['4']?.name === ''", timeout=5000)
                    cleared = True
                except PlaywrightTimeout:
                    cleared = False
                time.sleep(1.0)
                shown = page.evaluate("s => document.querySelector(s)?.value", seat_four)
                check("a cleared default name shows as \"Seat 4\" again", cleared and shown == "Seat 4",
                      f"host name {page.evaluate('() => installation.seats[4]?.name')!r}, box {shown!r}")
                check("no page errors", not page_errors, page_errors[:3])
                browser.close()
        finally:
            stop(fleet)
            stop(server)
            server_log.close()
            fleet_log.close()
            if FAILURES:
                print(open(os.path.join(temp, "server.log"), encoding="utf-8").read()[-1500:])
    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
