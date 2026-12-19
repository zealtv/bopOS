#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""Real-dashboard + simfleet verification for the Control tab (thread 37,
stitch 10).

Bob's rulings, each one a check:

  * the Dashboard tab is renamed CONTROL -- and an existing #dashboard bookmark
    still resolves, because renaming a route silently breaks links;
  * the target picker is a REUSABLE component (window.TargetPicker) rather than
    a widget belonging to this tab, and it scopes the surface below it;
  * the Seat choice is shared -- picking a Seat on the Seats tab is the Seat
    the picker lands on;
  * events and parameters share the manifest tree;

Also pins the correction that came with the ratification: the Control tab hosts
NO patch deployment -- the picker stays on the Patches tab.

The All/Groups/Seat radio model this file originally pinned was retired by
`02-component-unification/07`: Bob's unified picker is a chip disclosure where
All, groups and Seats mix freely, so the mode tabs became chips. What survives
unchanged is every ruling above -- a reusable component, scoping the surface,
following the shared Seat.

Owned by code surface (target-picker.js, facilitator.js, dashboard.js tabs).
"""

import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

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

FAILURES = []
RESERVED = set()
UID_A = "02:53:49:4d:00:01"
UID_B = "02:53:49:4d:00:02"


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


def make_fixture(root):
    patches = os.path.join(root, "patches")
    assets = os.path.join(root, "assets")
    patch = os.path.join(patches, "alpha")
    os.makedirs(patch)
    os.makedirs(assets)
    with open(os.path.join(patch, "main.bin"), "wb") as target:
        target.write(b"control-tab-verifier")
    with open(os.path.join(patch, "bopos.patch.json"), "w",
              encoding="utf-8") as target:
        json.dump({
            "engine": "test", "entrypoint": "main.bin",
            "params": [{"name": "density", "kind": "float", "min": 0, "max": 1,
                        "default": .2, "dashboard": True}],
            "events": [{"name": "go", "fields": [], "dashboard": True}],
            "caps": [], "slots": [],
        }, target)

    def seat(seat_id, name, uid, groups):
        return {"id": seat_id, "name": name, "positions": [[seat_id, 1]],
                "groups": groups, "bound": uid, "patch": "alpha",
                "params": {"density": .2}}

    state = {
        "schema": 1, "name": "Control tab rig",
        "fleet_patch": {"name": "alpha", "fingerprint": "a" * 64,
                        "staged_at": time.time()},
        # Remote keeps the per-device commands D8 took off Control, so the
        # fixture has to declare some for that half to be testable at all.
        "facilitator_commands": ["restart-engine", "reboot"],
        "groups": {"0": {"id": 0, "name": "front"}},
        "seats": {"1": seat(1, "Freda", UID_A, [0]),
                  "2": seat(2, "Sparks", UID_B, [])},
    }
    state_path = str(project_path(root))
    with open(state_path, "w", encoding="utf-8") as target:
        json.dump(state, target)
    return state_path


def surface(page):
    """The Control surface is mounted in this document since
    `3-iframe-retirement`. It is no longer a frame — but it is also no
    longer alone in its document, so every selector must be scoped to the
    Control host rather than reaching page-wide."""
    return page.locator("#control-column-host")


def reload_control(page, base_url):
    """A REAL reload of the Control tab.

    `page.goto(base_url + "#control")` from a page already on `base_url` is a
    same-document navigation — the fragment changes, nothing reloads, and a
    persistence check written that way passes on the live objects it was
    supposed to have thrown away. This one throws them away.
    """
    page.goto(base_url + "#control")
    page.reload()
    page.wait_for_selector("#ws-status.online")


def open_picker(scope):
    """Reveal a column's chips.

    The Control column's picker is CLOSED by default since
    `4-n-columns/1-columns-layout` (D4): its terse readout is the column's
    title, and an open picker costs ~180px of a 342px column, times N. Chips
    inside a closed `<details>` resolve but are never visible, so every chip
    click in this file goes through here.
    """
    if scope.locator(".target-picker[open]").count() == 0:
        scope.locator(".target-picker > summary").click()
    scope.locator(".target-picker[open]").wait_for()


SEAT_ONE = '.live-card[data-live-scope="seat"][data-live-id="1"]'
DENSITY_ROW = '.live-param[data-param-path="density"]'
SEEDED_CARDS = (
    "if (!sessionStorage.getItem('seeded')) { sessionStorage.setItem("
    "'seeded', '1'); localStorage.setItem('bopos.control.cards', "
    "JSON.stringify({version: 1, targets: ['all', '1']})); }")


def wait_until(page, expression, arg=None, timeout=4000):
    """True when the page expression holds within `timeout` ms. Bounded, so a
    regression fails the check rather than hanging the journey."""
    try:
        page.wait_for_function(expression, arg=arg, timeout=timeout)
        return True
    except PlaywrightTimeout:
        return False


def drag_tracks_pointer(page, card, label):
    """bug-1-slider-drag: a slider drag follows the held pointer.

    Each drag presses, then moves in three stages with the mouse still down,
    pausing long enough for the host's echo of the first `set_live_param` to
    arrive. Before the fix that echo re-appended every card, which blurred the
    slider and ended the drag at its first value on every attempt.
    """
    selector = f"#control-column-host {card} {DENSITY_ROW} input[type=range]"
    page.locator(selector).first.wait_for()
    start, ends = .2, (.8, .3, .9, .1, .7)
    stuck = []
    for end in ends:
        # One evaluate for scroll and rect: heartbeats re-render the card, so
        # a locator resolved between two calls can find nothing.
        box = page.evaluate("""s => {
          const node = document.querySelector(s);
          node.scrollIntoView({block: 'center'});
          const r = node.getBoundingClientRect();
          return {x: r.x, y: r.y, width: r.width, height: r.height};
        }""", selector)
        y = box["y"] + box["height"] / 2
        page.mouse.move(box["x"] + box["width"] * start, y)
        page.mouse.down()
        try:
            for stage in (1, 2, 3):
                target = start + (end - start) * stage / 3
                page.mouse.move(box["x"] + box["width"] * target, y, steps=4)
                page.wait_for_timeout(150)
                value = float(page.evaluate(
                    "s => document.querySelector(s).value", selector))
                if abs(value - target) > .06:
                    stuck.append((start, end, stage, target, value))
                    break
        finally:
            page.mouse.up()
        page.wait_for_timeout(300)
        start = end
    check(f"{label}: five drags each follow the pointer to their endpoint",
          not stuck, repr(stuck))


def slider_drag_journey(browser, base_url):
    page = browser.new_page(viewport={"width": 1440, "height": 1200})
    page.set_default_timeout(12000)
    page.add_init_script(SEEDED_CARDS)
    page.goto(base_url + "#control")
    page.wait_for_selector("#control-column-host .live-card "
                           "input[data-live-param]")
    page.wait_for_timeout(700)
    drag_tracks_pointer(page, '.live-card[data-live-scope="all"]',
                        "Control all card")
    drag_tracks_pointer(page, SEAT_ONE, "Control Seat card")
    page.close()


def automation_shows_journey(browser, base_url):
    """bug-1-slider-drag, second fault: automation shows without a refresh.

    Remote is already open with a button focused inside its generator drawer.
    That focus used to hold Remote's render guard indefinitely, so a
    generator applied from Control (or from Remote itself) ran on the devices
    while Remote's slider stayed static until a reload.
    """
    remote = browser.new_page(viewport={"width": 1024, "height": 900})
    remote.set_default_timeout(12000)
    remote.goto(base_url + "/facilitator")
    remote.wait_for_selector(f"{SEAT_ONE} input[data-live-param]")
    remote.locator(f"{SEAT_ONE} {DENSITY_ROW} [data-gen-toggle]").click()
    remote.locator(f'{SEAT_ONE} [data-gen-kind-tab="lfo"]').click()
    control = browser.new_page(viewport={"width": 1440, "height": 1200})
    control.set_default_timeout(12000)
    control.add_init_script(SEEDED_CARDS)
    control.goto(base_url + "#control")
    control.wait_for_selector(f"#control-column-host {SEAT_ONE} "
                              "input[data-live-param]")
    control.wait_for_timeout(700)
    control_seat = f"#control-column-host {SEAT_ONE}"
    control.locator(f"{control_seat} {DENSITY_ROW} [data-gen-toggle]").click()
    automated = ("s => document.querySelectorAll("
                 "s + ' .live-param.automated').length === 1")
    control.click(f"{control_seat} [data-gen-apply]")
    check("a generator applied on Control shows on an open Remote, no reload",
          wait_until(remote, automated, SEAT_ONE))
    check("the same generator shows on the Control card that applied it",
          wait_until(control, automated, control_seat))
    control.click(f"{control_seat} [data-gen-stop]")
    stopped = automated.replace("=== 1", "=== 0")
    check("Stop clears the automation on Remote",
          wait_until(remote, stopped, SEAT_ONE))
    remote.click(f"{SEAT_ONE} [data-gen-apply]")
    check("a generator applied on Remote shows on Remote itself",
          wait_until(remote, automated, SEAT_ONE))
    remote.click(f"{SEAT_ONE} [data-gen-stop]")
    wait_until(remote, stopped, SEAT_ONE)
    control.close()
    remote.close()


READ_FREE_ROW = """([prefix, rowSel]) => {
  const row = document.querySelector(prefix + ' ' + rowSel);
  if (!row) return null;
  const wrap = row.querySelector('.live-param-range-wrap');
  const box = row.querySelector('output.live-param-value');
  const input = row.querySelector('input[type=range]');
  return {
    automated: row.classList.contains('automated'),
    pulsing: row.classList.contains('auto-pulse'),
    mixed: row.classList.contains('mixed'),
    marker: !!row.querySelector('.live-param-marker'),
    dots: box.dataset.dots === 'true',
    text: box.textContent.trim(),
    boxLabel: box.getAttribute('aria-label'),
    label: input.getAttribute('aria-label'),
    fill: getComputedStyle(wrap.querySelector('.live-param-fill')).display,
    hatch: getComputedStyle(wrap.querySelector('.live-param-fill')).backgroundImage,
    line: getComputedStyle(wrap, '::after').display,
  };
}"""


def free_lfo_stop_fade_journey(browser, base_url):
    """bug-3-free-lfo-estimate: a free LFO's card never presents a position it
    cannot know, and Stop leaves the value unknown, not an estimate.

    Free means each device draws its own phase, so the dashboard has nothing
    true to show: the running row pulses with no marker, fill or position
    line; after Stop the row takes the existing mixed look and says
    "unknown" rather than showing the number the dashboard guessed; a fade
    started from there pulses (its origin is unknown on the devices too) and,
    once complete, the row shows the destination every device now holds.
    Control and Remote render the same component, so both are read.
    """
    control = browser.new_page(viewport={"width": 1440, "height": 1200})
    control.set_default_timeout(12000)
    control.add_init_script(SEEDED_CARDS)
    control.goto(base_url + "#control")
    control_seat = f"#control-column-host {SEAT_ONE}"
    control.wait_for_selector(f"{control_seat} input[data-live-param]")
    control.wait_for_timeout(700)
    remote = browser.new_page(viewport={"width": 1024, "height": 900})
    remote.set_default_timeout(12000)
    remote.goto(base_url + "/facilitator")
    remote.wait_for_selector(f"{SEAT_ONE} input[data-live-param]")

    def read(page, prefix):
        return page.evaluate(READ_FREE_ROW, [prefix, DENSITY_ROW])

    def settle(page, prefix, key, value):
        # Bounded poll in the page: heartbeats re-render the row.
        return wait_until(
            page,
            """([prefix, rowSel, key, value]) => {
              const row = document.querySelector(prefix + ' ' + rowSel);
              if (!row) return false;
              const states = {
                pulsing: row.classList.contains('auto-pulse'),
                mixed: row.classList.contains('mixed'),
                automated: row.classList.contains('automated'),
              };
              return states[key] === value;
            }""", [prefix, DENSITY_ROW, key, value], timeout=8000)

    # A free LFO from the drawer.
    control.locator(f"{control_seat} {DENSITY_ROW} [data-gen-toggle]").click()
    control.locator(f'{control_seat} [data-gen-kind-tab="lfo"]').click()
    # The checkbox sits under its pill; click what the operator clicks.
    control.locator(
        f'{control_seat} .live-gen-pill:has([data-param-lfo="free"])').click()
    control.click(f"{control_seat} [data-gen-apply]")
    check("a free LFO's row pulses on Control",
          settle(control, control_seat, "pulsing", True))
    check("a free LFO's row pulses on Remote",
          settle(remote, SEAT_ONE, "pulsing", True))
    for page, prefix, surface_name in ((control, control_seat, "Control"),
                                       (remote, SEAT_ONE, "Remote")):
        running = read(page, prefix)
        check(f"a running free LFO shows no marker, fill or position line "
              f"on {surface_name}",
              running["automated"] and not running["marker"]
              and running["dots"] and running["fill"] == "none"
              and running["line"] == "none", repr(running))
        check(f"a running free LFO's name says free on {surface_name}",
              running["label"] == "density, automated, free sine LFO",
              repr(running["label"]))

    # Stop: no estimate, the card's mixed look and the word "unknown".
    control.click(f"{control_seat} [data-gen-stop]")
    check("Stop of a free LFO shows the unknown (mixed) look on Control",
          settle(control, control_seat, "mixed", True))
    check("Stop of a free LFO shows the unknown (mixed) look on Remote",
          settle(remote, SEAT_ONE, "mixed", True))
    for page, prefix, surface_name in ((control, control_seat, "Control"),
                                       (remote, SEAT_ONE, "Remote")):
        stopped = read(page, prefix)
        check(f"a stopped free LFO shows dots, a hatched fill and no "
              f"position line on {surface_name}, no invented number",
              not stopped["automated"] and not stopped["pulsing"]
              and stopped["dots"] and stopped["text"] == "·····"
              and "repeating-linear-gradient" in stopped["hatch"]
              and stopped["line"] == "none", repr(stopped))
        check(f"a stopped free LFO says its value is unknown on {surface_name}",
              stopped["boxLabel"] == "density value, unknown"
              and stopped["label"] == "density, unknown", repr(stopped))
    stored = control.evaluate(
        "() => installation.seats['1'].params.density")
    check("the server stores the explicit unknown marker, not a number",
          stored is None, repr(stored))
    reloaded = browser.new_page(viewport={"width": 1440, "height": 1200})
    reloaded.set_default_timeout(12000)
    reloaded.add_init_script(SEEDED_CARDS)
    reloaded.goto(base_url + "#control")
    reloaded.wait_for_selector(f"{control_seat} input[data-live-param]")
    check("a page opened after Stop still shows unknown",
          settle(reloaded, control_seat, "mixed", True))
    reloaded.close()

    # A fade from there: nothing to animate from, so it pulses, then lands.
    control.locator(f'{control_seat} [data-gen-kind-tab="fade"]').click()
    control.locator(f"{control_seat} [data-param-segment-value]").fill("0.9")
    control.locator(f"{control_seat} [data-param-segment-duration]").fill("4")
    control.locator(f"{control_seat} [data-param-segment-unit]").select_option("s")
    control.click(f"{control_seat} [data-gen-apply]")
    check("a fade started from unknown pulses on Control",
          settle(control, control_seat, "pulsing", True))
    check("a fade started from unknown pulses on Remote",
          settle(remote, SEAT_ONE, "pulsing", True))
    fading = read(control, control_seat)
    check("a fade from unknown shows dots and no position while it runs",
          fading["dots"] and fading["fill"] == "none"
          and fading["line"] == "none" and not fading["mixed"],
          repr(fading))
    check("the fade's end clears the pulse on Control",
          settle(control, control_seat, "pulsing", False))
    check("the fade's end clears the pulse on Remote",
          settle(remote, SEAT_ONE, "pulsing", False))
    for page, prefix, surface_name in ((control, control_seat, "Control"),
                                       (remote, SEAT_ONE, "Remote")):
        landed = read(page, prefix)
        check(f"after the fade the row shows the destination on {surface_name}",
              not landed["mixed"] and not landed["automated"]
              and landed["text"] == "0.9" and landed["fill"] != "none",
              repr(landed))
    control.close()
    remote.close()


READ_ROW = """([prefix, rowSel]) => {
  const row = document.querySelector(prefix + ' ' + rowSel);
  if (!row) return null;
  const wrap = row.querySelector('.live-param-range-wrap');
  const marker = row.querySelector('.live-param-marker');
  const w = wrap.getBoundingClientRect();
  return {
    value: Number(row.querySelector('input[type=range]').value),
    automated: row.classList.contains('automated'),
    marker: marker ? (marker.getBoundingClientRect().right - w.left) / w.width - 1 : null,
  };
}"""


def clock_skew_journey(browser, base_url):
    """bug-2-clock-skew-automation: a browser whose clock differs from the
    host's still shows a fade and a synchronised LFO where the host has them.

    The page used to work out how far a generator had run from the host's
    `sent_at` and its own clock. A browser 60 s ahead saw a 6 s fade as long
    finished (never automated, already at its target); one 60 s behind saw it
    never start; one 2.5 s ahead drew the LFO half a cycle out. The reference
    page keeps the real clock (this process shares the host's), and each
    skewed page, Control and Remote, must agree with it.
    """
    reference = browser.new_page(viewport={"width": 1440, "height": 1200})
    reference.set_default_timeout(12000)
    reference.add_init_script(SEEDED_CARDS)
    reference.goto(base_url + "#control")
    ref_seat = f"#control-column-host {SEAT_ONE}"
    reference.wait_for_selector(f"{ref_seat} input[data-live-param]")
    reference.wait_for_timeout(700)

    def open_drawer():
        if reference.locator(f"{ref_seat} [data-gen-apply]").count() == 0:
            reference.locator(
                f"{ref_seat} {DENSITY_ROW} [data-gen-toggle]").click()
            reference.wait_for_selector(f"{ref_seat} [data-gen-apply]")

    def apply_fade():
        open_drawer()
        reference.locator(f'{ref_seat} [data-gen-kind-tab="fade"]').click()
        reference.fill(f"{ref_seat} [data-param-segment-value]", "0.9")
        reference.fill(f"{ref_seat} [data-param-segment-duration]", "6")
        reference.click(f"{ref_seat} [data-gen-apply]")

    def apply_lfo():
        reference.locator(f'{ref_seat} [data-gen-kind-tab="lfo"]').click()
        reference.fill(f'{ref_seat} [data-param-lfo="period"]', "7")
        free = reference.locator(f'{ref_seat} [data-param-lfo="free"]')
        if free.is_checked():
            reference.locator(ref_seat).get_by_text("free", exact=True).first.click()
        reference.click(f"{ref_seat} [data-gen-apply]")

    def stop():
        reference.click(f"{ref_seat} [data-gen-stop]")
        wait_until(reference, "s => document.querySelectorAll("
                   "s + ' .live-param.automated').length === 0", SEAT_ONE)

    for offset_ms in (60000, 2500, -60000):
        label = f"browser clock {offset_ms / 1000:+g} s"
        context = browser.new_context(viewport={"width": 1440, "height": 1200})
        context.add_init_script(
            "const realNow = Date.now.bind(Date);"
            f"Date.now = () => realNow() + ({offset_ms});")
        context.add_init_script(SEEDED_CARDS)
        control = context.new_page()
        remote = context.new_page()
        for page in (control, remote):
            page.set_default_timeout(12000)
        control.goto(base_url + "#control")
        remote.goto(base_url + "/facilitator")
        control_prefix = f"#control-column-host {SEAT_ONE}"
        control.wait_for_selector(f"{control_prefix} input[data-live-param]")
        remote.wait_for_selector(f"{SEAT_ONE} input[data-live-param]")
        pages = (("Control", control, control_prefix),
                 ("Remote", remote, SEAT_ONE))

        def sample():
            ref = reference.evaluate(READ_ROW, [ref_seat, DENSITY_ROW])
            out = {}
            for name, page, prefix in pages:
                out[name] = page.evaluate(READ_ROW, [prefix, DENSITY_ROW])
            return ref, out

        apply_fade()
        reference.wait_for_timeout(1200)
        def fade_tracks(ref, row):
            return (row is not None and row["automated"]
                    and ref is not None
                    and abs(row["value"] - ref["value"]) < .12)

        for step in range(2):
            # Poll, don't read once: the host and the page each redraw on
            # their own tick, so one read can catch one side a step ahead
            # (it flaked 3 times in the v1.3.3 run, 2026-12-20). A page
            # misreading the clock by 60 s stays wrong for the whole window.
            deadline = time.monotonic() + 1.5
            while True:
                ref, seen = sample()
                if all(fade_tracks(ref, row) for row in seen.values()) or time.monotonic() > deadline:
                    break
                reference.wait_for_timeout(100)
            for name, row in seen.items():
                ok = fade_tracks(ref, row)
                check(f"{label}: {name} fade tracks the host "
                      f"(sample {step + 1})", ok, f"reference={ref} page={row}")
            reference.wait_for_timeout(1800)
        reference.wait_for_timeout(2200)
        stop()
        reference.wait_for_timeout(600)

        open_drawer()
        apply_lfo()
        reference.wait_for_timeout(1500)
        for step in range(3):
            ref, seen = sample()
            for name, row in seen.items():
                ok = (row is not None and row["marker"] is not None
                      and ref is not None and ref["marker"] is not None
                      and abs(row["marker"] - ref["marker"]) < .12)
                check(f"{label}: {name} synchronised LFO tracks the host "
                      f"(sample {step + 1})", ok, f"reference={ref} page={row}")
            reference.wait_for_timeout(900)
        stop()
        context.close()
    reference.close()


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-control-tab-") as temp:
        state_path = make_fixture(temp)
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
        http_port = free_port(socket.SOCK_STREAM)
        listen_port = free_port(socket.SOCK_DGRAM)
        send_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        server_log = open(os.path.join(temp, "server.log"), "w",
                          encoding="utf-8")
        fleet_log = open(os.path.join(temp, "fleet.log"), "w",
                         encoding="utf-8")
        server = fleet = None
        try:
            server = launch_dashboard([
                sys.executable, os.path.join(REPO, "dashboard", "server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(listen_port),
                "--send-port", str(send_port),
                "--osc-target", "127.0.0.1", "--data-dir", data_root(state_path),
                "--assets-dir", assets, "--patches-dir", patches,
                "--public-url", base_url,
            ], cwd=REPO, stdout=server_log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            fleet = subprocess.Popen([
                sys.executable, os.path.join(REPO, "tools", "simfleet.py"),
                "--devices", "2", "--target", "127.0.0.1",
                "--report-port", str(listen_port),
                "--cmd-port", str(send_port),
                "--hb-interval", "0.5", "--boot-secs", "0.2",
                "--patches-dir", patches, "--assets-dir", assets,
                "--manifest", os.path.join(patches, "alpha",
                                           "bopos.patch.json"),
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440,
                                                  "height": 1200})
                page.set_default_timeout(12000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("dialog", lambda dialog: dialog.accept())

                # --- the rename, and the old bookmark ---
                page.goto(base_url + "#dashboard")
                page.wait_for_selector("#ws-status.online")
                check("the tab is labelled Control",
                      page.locator("#tab-button-control").inner_text().strip()
                      == "Control")
                check("an existing #dashboard bookmark still opens the tab",
                      page.locator("#tab-control").get_attribute("hidden")
                      is None)
                check("no tab is still called Dashboard",
                      page.locator('[data-tab="dashboard"]').count() == 0)

                # --- 02-component-unification/03-chrome-reclamation ---
                # The standalone view moved into the tab bar and is named
                # Remote. It is an <a> to another document, so it must sit
                # BESIDE role="tablist"; inside it, assistive tech announces a
                # ninth tab that isn't one.
                check("the standalone view is a tab-bar link named Remote",
                      page.locator(".primary-tabs #facilitator-link")
                      .inner_text().strip() == "Remote")
                check("the Remote link points at the standalone view",
                      page.locator("#facilitator-link").get_attribute("href")
                      == "/facilitator")
                check("the Remote link is outside the tablist",
                      page.locator('[role="tablist"] #facilitator-link')
                      .count() == 0)
                # Scoped to the primary list on purpose: the Seats sidebar and
                # the Monitor dock are tablists too.
                check("the primary tablist still holds exactly the eight tabs",
                      page.locator('#primary-tabs[role="tablist"] [role="tab"]')
                      .count() == 8)
                check("the dead Control heading is gone",
                      page.locator("#tab-control h2").count() == 0
                      and page.locator("#tab-control .eyebrow").count() == 0)

                # --- the Control tab hosts no patch deployment ---
                check("the Control tab hosts no patch picker",
                      page.locator("#tab-control #patch-select").count()
                      == 0)
                check("the patch list is on the Patches tab",
                      page.locator("#tab-patches #patch-list").count() == 1)

                # --- the picker is the reusable component ---
                frame = surface(page)
                frame.locator(".target-picker").wait_for()
                check("the picker is a reusable component, not a local widget",
                      page.evaluate(
                          "() => typeof window.TargetPicker?.create"
                          " === 'function'"))
                chips = frame.locator(
                    ".target-picker [data-target-toggle]").all_text_contents()
                check("the picker offers All, the group and both Seats as chips",
                      [item.strip() for item in chips]
                      == ["All", "frontg0", "1", "2"], repr(chips))

                # Events and parameters share the manifest's order in one tree.
                check("the retired top event panel is gone",
                      page.evaluate(
                          "() => !document.querySelector('#event-panel')"
                          " && !document.querySelector('#event-lead')"))
                check("legacy declarations share one Control tree in projected order",
                      page.evaluate("""() => {
                        const card=document.querySelector('#control-column-host .live-card');
                        const trees=card.querySelectorAll('.live-control-section-tree');
                        return trees.length === 1 && JSON.stringify(
                          [...trees[0].children].filter(e => e.matches('.live-param,.live-param-event'))
                            .map(e => e.dataset.paramPath)) === JSON.stringify(['go','density']);
                      }"""))

                # --- the filter scopes the surface ---
                frame.locator('.live-card[data-live-scope="all"]').wait_for()
                check("All shows the aggregate card only",
                      frame.locator(".live-card").count() == 1)

                # One card has one target. A second chip replaces the first;
                # mixtures now require a second card.
                open_picker(frame)
                frame.locator('[data-target-toggle="g0"]').click()
                frame.locator('.live-card[data-live-scope="group"]').wait_for()
                check("a group chip shows that group's card only",
                      frame.locator(".live-card").count() == 1
                      and frame.locator(
                          '.live-card[data-live-scope="group"]').count() == 1)
                frame.locator('[data-target-toggle="2"]').click()
                frame.locator('.live-card[data-live-scope="seat"]').wait_for()
                check("a second target replaces rather than mixes",
                      frame.locator(".live-card").count() == 1
                      and frame.locator(
                          '.live-card[data-live-scope="seat"]'
                          '[data-live-id="2"]').count() == 1
                      and frame.locator(
                          '.live-card[data-live-scope="group"]').count() == 0)
                frame.locator('[data-target-toggle="all"]').click()
                frame.locator('.live-card[data-live-scope="all"]').wait_for()
                check("All is exclusive with everything else",
                      frame.locator(".live-card").count() == 1)

                # --- Control does NOT follow the Seats tab's focus Seat ---
                # SUPERSEDED: this checked the opposite until
                # `08-control-tab-columns/1-columns-design` D7 (Bob,
                # 2026-07-31), which retired `followFocusSeat` on Control
                # outright, at every N. A column that silently re-aims itself
                # because someone selected a Seat in another tab is wrong as
                # soon as there is more than one column, and it was ambient
                # rather than asked for even at N=1. The Seats → Control
                # workflow returns as an explicit action, owned by `4-n-columns`.
                page.click("#tab-button-seats")
                page.wait_for_selector("#tab-seats:not([hidden])")
                # The row's centre is its name <input>, and the row's click
                # handler deliberately ignores clicks inside inputs — aim at
                # the ID label instead.
                page.click('#assigned .device-row[data-seat-id="2"] small')
                page.click("#tab-button-control")
                frame = surface(page)
                frame.locator('.live-card[data-live-scope="all"]').wait_for()
                check("choosing a Seat elsewhere does not re-aim Control",
                      frame.locator(".live-card").count() == 1
                      and frame.locator('.live-card[data-live-scope="seat"]')
                      .count() == 0)
                # The target moves only when the operator moves it.
                open_picker(frame)
                frame.locator('[data-target-toggle="2"]').click()
                frame.locator(
                    '.live-card[data-live-scope="seat"][data-live-id="2"]'
                ).wait_for(timeout=15000)
                check("choosing a Seat chip in the column does aim it",
                      frame.locator('.live-card[data-live-scope="seat"]')
                      .get_attribute("data-live-id") == "2")

                # --- D8: chrome demoted off the Control card -----------------
                # Six chrome controls per card, times three cards in a mixture,
                # times N columns, was fifty-four before a single parameter.
                # `Send all` is a rescue action for a returning node and moved
                # to an overflow; device lifecycle belongs to the Devices tab
                # and left the column entirely, replaced by a hand-off.
                card = frame.locator('.live-card[data-live-scope="seat"]')
                check("the Control card carries no device-command disclosure",
                      card.locator(".device-commands").count() == 0)
                check("Send all is behind the overflow, not in the head",
                      card.locator(".live-card-overflow .send-all").count() == 1
                      and not card.locator(".send-all").is_visible())
                card.locator(".live-card-overflow > summary").click()
                card.locator(".live-card-overflow[open]").wait_for()
                # The hand-off is offered only once this Seat HAS a device to
                # hand off to, so it waits for the binding rather than racing
                # the heartbeat that carries it.
                card.locator("[data-open-device]").wait_for()
                check("the overflow holds Send all and the device hand-off",
                      card.locator(".send-all").is_visible()
                      and card.locator("[data-open-device]").is_visible())
                # The hand-off follows `07`'s "Set patch…" pattern: it selects
                # the device and switches tabs, rather than carrying the
                # commands themselves back into a live parameter panel.
                uid = card.locator("[data-open-device]").get_attribute(
                    "data-open-device")
                card.locator("[data-open-device]").click()
                page.wait_for_selector("#tab-devices:not([hidden])")
                check("the hand-off opens that device on the Devices tab",
                      page.evaluate("() => selected") == uid,
                      repr(page.evaluate("() => selected")))
                page.click("#tab-button-control")
                frame = surface(page)

                # A target removed from the venue removes its card; it must
                # never widen into All behind the operator's back.
                page.click("#tab-button-seats")
                page.wait_for_selector("#tab-seats:not([hidden])")
                page.fill("#seat-id", "5")
                page.click("#seat-reindex")
                page.click("#tab-button-control")
                frame = surface(page)
                page.wait_for_function(
                    "() => document.querySelectorAll("
                    "'#control-column-host .control-column').length === 0")
                stored_cards = json.loads(page.evaluate(
                    "() => localStorage.getItem('bopos.control.cards')"))
                check("a lost target is never widened to every Seat",
                      stored_cards == {"version": 1, "targets": []},
                      repr(stored_cards))
                check("the removed target removes its card and controls",
                      frame.locator(".live-card").count() == 0)

                # --- authored card set, derived order ----------------------
                columns = page.locator("#control-column-host .control-column")
                page.evaluate(
                    """() => {
                      localStorage.removeItem('bopos.control.cards');
                      localStorage.setItem('bopos.control.columns', JSON.stringify([
                        {id:'old-seat', target:['5'], open:true},
                        {id:'old-all', target:['all'], open:false},
                        {id:'duplicate', target:['5'], open:false}
                      ]));
                    }""")
                reload_control(page, base_url)
                columns.first.locator(".live-card").wait_for()
                stored_cards = json.loads(page.evaluate(
                    "() => localStorage.getItem('bopos.control.cards')"))
                check("legacy columns migrate to a unique target set",
                      stored_cards == {"version": 1,
                                       "targets": ["all", "5"]},
                      repr(stored_cards))
                check("migration discards authored order and sorts All first",
                      columns.count() == 2
                      and columns.nth(0).locator(
                          '.live-card[data-live-scope="all"]').count() == 1
                      and columns.nth(1).locator(
                          '.live-card[data-live-scope="seat"]'
                          '[data-live-id="5"]').count() == 1)
                check("every committed card can be closed, including the last",
                      columns.first.locator(".control-column-close")
                      .is_visible())

                page.click("#control-add-column")
                page.wait_for_function(
                    "() => document.querySelectorAll("
                    "'#control-column-host .control-column').length === 3")
                draft = columns.nth(2)
                check("+ card creates one transient open picker",
                      draft.locator(".target-picker[open]").count() == 1)
                page.click("#control-add-column")
                check("a second + focuses rather than duplicates the draft",
                      columns.count() == 3)
                check("targets already represented by cards are disabled",
                      draft.locator('[data-target-toggle="all"]').is_disabled()
                      and draft.locator('[data-target-toggle="5"]')
                      .is_disabled())
                draft.locator('[data-target-toggle="g0"]').click()
                columns.nth(1).locator(
                    '.live-card[data-live-scope="group"]').wait_for()
                check("committing a draft re-sorts it between All and Seats",
                      columns.nth(0).locator(
                          '.live-card[data-live-scope="all"]').count() == 1
                      and columns.nth(1).locator(
                          '.live-card[data-live-scope="group"]'
                          '[data-live-id="0"]').count() == 1
                      and columns.nth(2).locator(
                          '.live-card[data-live-scope="seat"]'
                          '[data-live-id="5"]').count() == 1)
                page.wait_for_function(
                    "() => document.querySelector("
                    "'#control-column-host .control-column:nth-child(2)')"
                    "?.classList.contains('target-card-group')")
                identity = page.evaluate("""() => {
                  const items=[...document.querySelectorAll(
                    '#control-column-host>.control-column')];
                  return items.map(item => ({
                    classes:item.className,
                    width:getComputedStyle(item).borderTopWidth,
                    style:getComputedStyle(item).borderTopStyle,
                    colour:getComputedStyle(item).borderTopColor,
                    shadow:getComputedStyle(item).boxShadow,
                  }));
                }""")
                check("Control paints All and stable group identity strokes",
                      "target-card-all" in identity[0]["classes"]
                      and identity[0]["width"] == "3px"
                      and identity[0]["colour"] == "rgb(255, 255, 255)"
                      and identity[0]["shadow"] != "none"
                      and "target-card-group" in identity[1]["classes"]
                      and identity[1]["colour"] == "rgb(86, 180, 233)"
                      and identity[1]["style"] == "solid",
                      repr(identity))
                check("Seat cards retain the neutral one-pixel face",
                      identity[2]["width"] == "1px"
                      and "target-card-group" not in identity[2]["classes"],
                      repr(identity[2]))
                stored_cards = json.loads(page.evaluate(
                    "() => localStorage.getItem('bopos.control.cards')"))
                check("only target membership is persisted",
                      stored_cards == {"version": 1,
                                       "targets": ["all", "g0", "5"]},
                      repr(stored_cards))

                before = page.evaluate("installation.seats['1'].params.density")
                slider = columns.nth(2).locator('input[type="range"]').first
                slider.wait_for()
                page.wait_for_function("() => [...document.querySelectorAll("
                                       "'#control-column-host input[type=\"range\"]')"
                                       "].at(-1)?.onchange != null")
                slider.fill("0.8")
                slider.dispatch_event("change")
                page.wait_for_function("installation.seats['5'].params.density === 0.8")
                check("a Seat send preserves other Seat values and card targets",
                      columns.first.locator(".live-card").count() == 1
                      and columns.first.locator(
                          '.live-card[data-live-scope="all"]').count() == 1
                      and page.evaluate("installation.seats['1'].params.density")
                      == before)
                check("one live region per card",
                      page.locator("#control-column-host .live-param-status")
                      .count() == 0
                      and page.locator(
                          "#control-column-host .control-column-status")
                      .count() == 3)

                reload_control(page, base_url)
                columns.nth(2).locator(".live-card").wait_for()
                check("the target set and derived order survive reload",
                      columns.count() == 3
                      and [card.get_attribute("data-live-scope")
                           for card in columns.locator(".live-card").all()]
                      == ["all", "group", "seat"])

                # --- the explicit replacement for the retired ambient follow ---
                page.click("#tab-button-seats")
                page.wait_for_selector("#tab-seats:not([hidden])")
                page.click('#assigned .device-row[data-seat-id="1"] small')
                page.click("#seat-open-control")
                page.wait_for_selector("#tab-control:not([hidden])")
                page.wait_for_function(
                    "() => document.querySelectorAll("
                    "'#control-column-host .control-column').length === 4")
                check("Open in Control adds a card for that Seat",
                      columns.nth(2).locator(
                          '.live-card[data-live-scope="seat"]'
                          '[data-live-id="1"]').count() == 1
                      and columns.nth(3).locator(
                          '.live-card[data-live-scope="seat"]'
                          '[data-live-id="5"]').count() == 1)
                # Asked for twice, it FOCUSES rather than duplicating.
                page.click("#tab-button-seats")
                page.click('#assigned .device-row[data-seat-id="1"] small')
                page.click("#seat-open-control")
                page.wait_for_selector("#tab-control:not([hidden])")
                page.wait_for_timeout(400)
                check("asked twice, it focuses the card it already opened",
                      columns.count() == 4)

                columns.nth(1).locator(".control-column-close").click()
                page.wait_for_function(
                    "() => document.querySelectorAll("
                    "'#control-column-host .control-column').length === 3")
                check("closing a card removes its target",
                      columns.count() == 3
                      and columns.locator(
                          '.live-card[data-live-scope="group"]').count() == 0)
                reload_control(page, base_url)
                columns.nth(2).locator(".live-card").wait_for()
                check("closing persists and no drag affordance remains",
                      columns.count() == 3
                      and page.locator(".control-column-grip").count() == 0)

                check("no page errors", not errors, repr(errors))

                standalone = browser.new_page(viewport={"width": 1024,
                                                        "height": 768})
                standalone_errors = []
                standalone.on(
                    "pageerror",
                    lambda error: standalone_errors.append(str(error)))
                standalone.goto(base_url + "/facilitator")
                standalone.wait_for_function(
                    "() => document.querySelector('#ws-status')"
                    "?.classList.contains('online')")
                standalone.locator(".live-card").first.wait_for()
                check("Remote has labels rather than target pickers",
                      standalone.locator(".target-picker").count() == 0)
                remote_cards = standalone.locator(".live-card")
                check("Remote derives All, every group and every Seat",
                      [(card.get_attribute("data-live-scope"),
                        card.get_attribute("data-live-id"))
                       for card in remote_cards.all()]
                      == [("all", None), ("group", "0"),
                          ("seat", "1"), ("seat", "5")])
                check("Remote consumes the same All and group strokes",
                      remote_cards.nth(0).get_attribute("class")
                      .find("target-card-all") >= 0
                      and remote_cards.nth(1).get_attribute("class")
                      .find("target-card-group") >= 0)
                remote_layout = standalone.evaluate("""() => {
                  const cards=[...document.querySelectorAll('.live-card')];
                  const controls=document.querySelector('#controls');
                  const master=document.querySelector('#master-row');
                  const mute=document.querySelector('#silence');
                  return {
                    widths:cards.map(card=>card.getBoundingClientRect().width),
                    controls:getComputedStyle(controls).position,
                    controlsBottom:Math.round(
                      innerHeight-controls.getBoundingClientRect().bottom),
                    inline:Math.abs(master.getBoundingClientRect().top-
                      mute.getBoundingClientRect().top)<2,
                    mute:mute.textContent,
                  };
                }""")
                check("Remote cards respect the 560px ceiling",
                      max(remote_layout["widths"]) <= 560.5,
                      repr(remote_layout["widths"]))
                check("Remote master and MUTE stay inline in a bottom bar",
                      remote_layout["controls"] == "fixed"
                      and abs(remote_layout["controlsBottom"]) <= 1
                      and remote_layout["inline"]
                      and remote_layout["mute"] == "MUTE",
                      repr(remote_layout))
                # Remote commands follow the same derived All/group/Seat card
                # targets as params and events; there is no global strip.
                command_shapes = [
                    card.locator("[data-target-command]").evaluate_all(
                        "nodes => nodes.map(node => [node.dataset.liveScope,"
                        " node.dataset.liveId||null,node.dataset.targetCommand])")
                    for card in remote_cards.all()
                ]
                check("every Remote card carries its targeted command disclosure",
                      len(command_shapes) == 4
                      and all(len(commands) == 2 for commands in command_shapes)
                      and [commands[0][:2] for commands in command_shapes]
                      == [["all", None], ["group", "0"],
                          ["seat", "1"], ["seat", "5"]],
                      repr(command_shapes))
                remote_card = standalone.locator(
                    '.live-card[data-live-scope="seat"]').first
                check("Remote has no command strip outside target cards",
                      standalone.locator("#facilitator-commands").count() == 0)
                check("Remote offers no Devices-tab hand-off",
                      remote_card.locator("[data-open-device]").count() == 0)
                check("no standalone page errors", not standalone_errors,
                      repr(standalone_errors))
                standalone.close()
                slider_drag_journey(browser, base_url)
                automation_shows_journey(browser, base_url)
                clock_skew_journey(browser, base_url)
                free_lfo_stop_fade_journey(browser, base_url)
                browser.close()
        finally:
            stop_process(fleet)
            stop_process(server)
            server_log.close()
            fleet_log.close()

    print()
    if FAILURES:
        print("FAILED: " + "; ".join(FAILURES))
        return 1
    print("Control tab checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
