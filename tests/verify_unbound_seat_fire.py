#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""An unbound or offline Seat's card must not offer a working fire button.

`control-surface.js` says an offline or unbound target must not put a datagram
on the wire for nobody. Device detail already gated on `!seat || !live`; the
Control card and Remote passed only "has no members" (bug-7). This journey
renders a bound online Seat, an unbound Seat and a bound-but-offline Seat in
both hosts and checks the fire buttons, the stated reason, and that the
parameters of an unbound Seat stay editable.
"""

import json
import os
import random
import re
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
UID_A = "02:53:49:4d:00:01"
UID_B = "02:53:49:4d:00:02"
UID_OFFLINE = "02:53:49:4d:00:99"


def check(label, condition, detail=""):
    print("[{}] {}{}".format(
        "PASS" if condition else "FAIL", label,
        " -- " + detail if detail and not condition else ""), flush=True)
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


def stop_process(process):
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


def read_log(path):
    try:
        with open(path, encoding="utf-8") as source:
            return source.read()
    except OSError:
        return ""


def make_fixture(root):
    patches = os.path.join(root, "patches")
    assets = os.path.join(root, "assets")
    patch = os.path.join(patches, "alpha")
    os.makedirs(patch)
    os.makedirs(assets)
    with open(os.path.join(patch, "main.bin"), "wb") as target:
        target.write(b"unbound-seat-fire-verifier")
    with open(os.path.join(patch, "bopos.patch.json"), "w",
              encoding="utf-8") as target:
        json.dump({
            "engine": "test", "entrypoint": "main.bin",
            "params": [{"name": "density", "kind": "float", "min": 0,
                        "max": 1, "default": .2, "dashboard": True}],
            "events": [{"name": "strike", "fields": [
                {"name": "element0", "kind": "float", "default": 64.0}],
                "dashboard": True}],
            "caps": [], "slots": [],
        }, target)

    def seat(seat_id, name, uid):
        return {"id": seat_id, "name": name, "positions": [[seat_id, 1]],
                "groups": [], "bound": uid, "patch": "alpha",
                "params": {"density": .2}}

    state = {
        "schema": 1, "name": "Unbound seat fire rig",
        "fleet_patch": {"name": "alpha", "fingerprint": "a" * 64,
                        "staged_at": time.time()},
        "groups": {},
        "seats": {"1": seat(1, "Bound", UID_A),
                  "2": seat(2, "Unbound", None),
                  "3": seat(3, "Gone", UID_OFFLINE)},
    }
    state_path = str(project_path(root))
    with open(state_path, "w", encoding="utf-8") as target:
        json.dump(state, target)
    return state_path


CARD_JS = """
(id) => {
  const card = document.querySelector(
    `.live-card[data-live-scope="seat"][data-live-id="${id}"]`);
  if (!card) return null;
  const fire = card.querySelector(".live-param-event .live-event-send");
  const range = card.querySelector('input[type="range"][data-live-param]');
  const note = card.querySelector(".live-events-reason");
  return {offline: card.classList.contains("offline"),
          fire: !!fire, fireDisabled: fire ? fire.disabled : null,
          rangeDisabled: range ? range.disabled : null,
          reason: note ? note.textContent.trim() : null};
}
"""


def card_state(page, seat_id):
    return page.evaluate(CARD_JS, seat_id)


def wait_online(page, where):
    # Wait for the simfleet device to report, so Seat 1 reads online.
    ready = ("() => { const card = document.querySelector("
             "'.live-card[data-live-scope=\"seat\"][data-live-id=\"1\"]');"
             " return !!card && !card.classList.contains('offline'); }")
    try:
        page.wait_for_function(ready)
    except Exception:
        print(where + ": Seat 1 never read online; cards:",
              page.evaluate("() => [...document.querySelectorAll('.live-card')]"
                            ".map(c => c.className + ' ' + c.dataset.liveId)"))
        raise


def check_cards(where, bound, unbound, gone):
    check(where + ": bound online Seat keeps a live fire button",
          bound and bound["fire"] and bound["fireDisabled"] is False
          and bound["reason"] is None, repr(bound))
    check(where + ": unbound Seat's fire button is disabled",
          unbound and unbound["fire"] and unbound["fireDisabled"] is True,
          repr(unbound))
    check(where + ": unbound Seat says why",
          unbound and unbound["reason"] and "Unbound" in unbound["reason"],
          repr(unbound))
    check(where + ": unbound Seat's parameters stay editable",
          unbound and unbound["rangeDisabled"] is False, repr(unbound))
    check(where + ": offline bound Seat's fire button is disabled with a reason",
          gone and gone["fireDisabled"] is True and gone["reason"]
          and "Offline" in gone["reason"], repr(gone))


def start_rig(temp, with_fleet, sim_flags=()):
    """Start a dashboard (and, for Live, a simfleet) on private ports."""
    state_path = make_fixture(temp)
    assets = os.path.join(temp, "assets")
    patches = os.path.join(temp, "patches")
    http_port = free_port(socket.SOCK_STREAM)
    listen_port = free_port(socket.SOCK_DGRAM)
    send_port = free_port(socket.SOCK_DGRAM)
    base_url = f"http://127.0.0.1:{http_port}"
    server_log = open(os.path.join(temp, "server.log"), "w", encoding="utf-8")
    fleet_log = open(os.path.join(temp, "fleet.log"), "w", encoding="utf-8")
    server = launch_dashboard([
        sys.executable, os.path.join(REPO, "dashboard", "server.py"),
        "--host", "127.0.0.1", "--port", str(http_port),
        "--listen-port", str(listen_port), "--send-port", str(send_port),
        "--osc-target", "127.0.0.1", "--data-dir", data_root(state_path),
        "--assets-dir", assets, "--patches-dir", patches,
        "--public-url", base_url, *sim_flags,
    ], cwd=REPO, stdout=server_log, stderr=subprocess.STDOUT)
    fleet = None
    try:
        wait_http(base_url, server)
        if with_fleet:
            # No simfleet in the Simulation phase: audition.py binds the same
            # command port without SO_REUSEPORT and would exit at once.
            fleet = subprocess.Popen([
                sys.executable, os.path.join(REPO, "tools", "simfleet.py"),
                "--devices", "1", "--target", "127.0.0.1",
                "--report-port", str(listen_port),
                "--cmd-port", str(send_port),
                "--hb-interval", "0.5", "--boot-secs", "0.2",
                "--patches-dir", patches, "--assets-dir", assets,
                "--manifest", os.path.join(
                    patches, "alpha", "bopos.patch.json"),
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)
    except BaseException:
        stop_process(server)
        raise
    return base_url, [fleet, server, server_log, fleet_log]


def stop_rig(parts):
    fleet, server, server_log, fleet_log = parts
    stop_process(fleet)
    stop_process(server)
    server_log.close()
    fleet_log.close()


def set_chip(page, host, seat_id, want_on):
    """Click a target chip until it reads the wanted state.

    The picker re-renders on every heartbeat, and a click can land on a node
    whose handler is not bound yet, so a single click is not enough. A click is
    sent only while the chip is in the wrong state, so a click that did land is
    never undone. Only ever asked to turn a chip on.
    """
    chip = f'[data-target-toggle="{seat_id}"]'
    on = f'{chip}.on'
    for _attempt in range(15):
        if (host.locator(on).count() > 0) == want_on:
            return
        host.locator(chip).evaluate("(element) => element.click()")
        try:
            page.wait_for_function(
                "([selector, want]) => "
                "(document.querySelector('#control-column-host ' + selector)"
                " !== null) === want",
                arg=[on, want_on], timeout=1500)
        except Exception:
            pass
    raise RuntimeError(f"chip {seat_id} never became {'on' if want_on else 'off'}")


def live_phase(browser, base_url, errors):
    page = browser.new_page(viewport={"width": 1440, "height": 1200})
    page.set_default_timeout(12000)
    page.on("pageerror", lambda error: errors.append(str(error)))

    # Control tab: select each Seat in turn and read its card. Un-selecting a
    # lone chip did not take in this rig, so Seats are only ever turned on.
    page.goto(base_url + "#control")
    page.wait_for_selector("#ws-status.online", state="attached")
    host = page.locator("#control-column-host")
    host.locator('.live-card[data-live-scope="all"]').wait_for(
        state="attached")
    host.locator(".target-picker:not([open]) > summary").click()
    host.locator(".target-picker[open]").wait_for()
    states = {}
    for seat_id in (1, 2, 3):
        set_chip(page, host, seat_id, True)
        host.locator('.live-card[data-live-scope="seat"]'
                     f'[data-live-id="{seat_id}"] .live-param-event'
                     ).wait_for(state="attached")
        if seat_id == 1:
            wait_online(page, "Control")
        states[seat_id] = card_state(page, seat_id)
    check_cards("Control", states[1], states[2], states[3])

    # Remote renders every Seat together.
    remote = browser.new_page(viewport={"width": 1024, "height": 900})
    remote.set_default_timeout(12000)
    remote.on("pageerror", lambda error: errors.append(str(error)))
    remote.goto(base_url + "/facilitator")
    remote.wait_for_selector(
        '.live-card[data-live-scope="seat"][data-live-id="3"]',
        state="attached")
    wait_online(remote, "Remote")
    check_cards("Remote", *(card_state(remote, n) for n in (1, 2, 3)))


def simulation_phase(browser, base_url, errors):
    """In Simulation every Seat, the unbound one included, has a virtual
    audition device, so the gate must follow that device, not Live state.
    `--sim-no-engine` makes those devices report engine_alive 0: online, but
    with nothing to receive a fire. (With a real engine they report 1 and the
    buttons are live; that half needs Pd and is not exercised here.)"""
    page = browser.new_page(viewport={"width": 1024, "height": 900})
    page.set_default_timeout(15000)
    page.on("dialog", lambda dialog: dialog.accept())
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base_url)
    page.wait_for_selector("#ws-status.online", state="attached")
    page.click("[data-execution-target=simulate]")
    page.wait_for_function(
        "() => installation.supervisor?.mode === 'simulate'"
        " && Object.values(installation.devices || {})"
        ".filter(d => d.virtual && d.online).length === 3")
    page.goto(base_url + "/facilitator")
    page.wait_for_selector(
        '.live-card[data-live-scope="seat"][data-live-id="2"]',
        state="attached")
    page.wait_for_function(
        "() => document.querySelector('.live-card[data-live-id=\"2\"] small')"
        "?.textContent.includes('online')")
    unbound = card_state(page, 2)
    check("Simulation: the unbound Seat has a virtual device, not 'unbound'",
          page.evaluate("() => document.querySelector("
                        "'.live-card[data-live-id=\"2\"] small')"
                        ".textContent") .endswith("online"))
    check("Simulation: an engineless virtual device gates its fire button",
          unbound and unbound["fireDisabled"] is True, repr(unbound))
    check("Simulation: the reason names the engine, not an unbound Seat",
          unbound and unbound["reason"]
          and "engine" in unbound["reason"].lower()
          and "Unbound" not in unbound["reason"], repr(unbound))
    check("Simulation: parameters stay editable",
          unbound and unbound["rangeDisabled"] is False, repr(unbound))


def main():
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            with tempfile.TemporaryDirectory(prefix="bopos-unbound-fire-") as temp:
                base_url, parts = start_rig(temp, with_fleet=True)
                try:
                    live_phase(browser, base_url, errors)
                finally:
                    stop_rig(parts)
            with tempfile.TemporaryDirectory(prefix="bopos-unbound-sim-") as temp:
                base_url, parts = start_rig(
                    temp, with_fleet=False,
                    sim_flags=("--sim-no-engine", "--sim-audio-backend", "none"))
                try:
                    simulation_phase(browser, base_url, errors)
                finally:
                    stop_rig(parts)
        finally:
            browser.close()
    check("no page errors", not errors, repr(errors))

    print()
    if FAILURES:
        print("FAILED: " + "; ".join(FAILURES))
        return 1
    print("Unbound seat fire checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
