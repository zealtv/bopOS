#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""Real-dashboard + simfleet verification that keyboard focus survives a card
re-render (bug-6-focus-loss-rerender; ux-6b audit finding 6).

A card repaints from its markup on every heartbeat and state echo. Focus used
to fall back to the page whenever the focused node was one of the buttons or
disclosures that render replaced: fire, the generator (∿), a branch
disclosure, the card head's disclosure, the overflow menu's summary, the
drawer's Apply, a toggle.

Each check tabs to the control with the real keyboard, waits until the render
has replaced that exact node (a marker on the old node disappears), and asks
whether focus is still on the control. A control that never gets replaced
fails too: a render held off for as long as focus rests on a button is its
own fault (bug-1-slider-drag, second fault).

Owned by code surface (control-column.js, target-picker.js).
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
MANIFEST = {
    "engine": "test", "entrypoint": "main.bin",
    "params": [
        {"name": "gate", "kind": "toggle", "default": 0, "dashboard": True},
        {"name": "density", "kind": "float", "min": 0, "max": 1,
         "default": .2, "dashboard": True},
        {"name": "cutoff", "kind": "float", "min": 0, "max": 1,
         "default": .5, "path": ["filter"], "dashboard": True},
    ],
    "events": [
        {"name": "strike", "dashboard": True, "fields": [
            {"name": "note", "kind": "float", "default": 64},
            {"name": "ring", "kind": "toggle", "default": 0}]},
        {"name": "ping", "fields": [], "dashboard": True},
    ],
    "caps": [], "slots": [],
}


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
    patch = os.path.join(root, "patches", "alpha")
    os.makedirs(patch)
    os.makedirs(os.path.join(root, "assets"))
    with open(os.path.join(patch, "main.bin"), "wb") as target:
        target.write(b"control-focus-verifier")
    with open(os.path.join(patch, "bopos.patch.json"), "w",
              encoding="utf-8") as target:
        json.dump(MANIFEST, target)

    def seat(seat_id, name, uid, groups):
        return {"id": seat_id, "name": name, "positions": [[seat_id, 1]],
                "groups": groups, "bound": uid, "patch": "alpha",
                "params": {"density": .2, "gate": 0, "filter/cutoff": .5}}

    state = {
        "schema": 1, "name": "Control focus rig",
        "fleet_patch": {"name": "alpha", "fingerprint": "a" * 64,
                        "staged_at": time.time()},
        "facilitator_commands": ["restart-engine", "reboot"],
        "groups": {"0": {"id": 0, "name": "front"}},
        "seats": {"1": seat(1, "Freda", UID_A, [0]),
                  "2": seat(2, "Sparks", UID_B, [])},
    }
    state_path = str(project_path(root))
    with open(state_path, "w", encoding="utf-8") as target:
        json.dump(state, target)
    return state_path


def wait_until(page, expression, arg=None, timeout=6000):
    """True when the page expression holds within `timeout` ms. Bounded, so a
    regression fails the check rather than hanging the journey."""
    try:
        page.wait_for_function(expression, arg=arg, timeout=timeout)
        return True
    except PlaywrightTimeout:
        return False


# The nth match of `selector` is the control; `sel` tells which one is focused.
FOCUSED_INDEX = """s => [...document.querySelectorAll(s)]
    .indexOf(document.activeElement)"""
MARK = """([s, i]) => { document.querySelectorAll(s)[i].dataset.focusProbe = '1'; }"""
REPLACED = """([s, i]) => { const e = document.querySelectorAll(s)[i];
    return !!e && !e.dataset.focusProbe; }"""
STILL_FOCUSED = """([s, i]) => document.activeElement ===
    document.querySelectorAll(s)[i]"""


def tab_to(page, selector, start=None):
    """Press Tab until the focused element matches `selector`. True if reached."""
    if start:
        page.locator(start).focus()
    else:
        page.evaluate("() => document.activeElement?.blur()")
    for _ in range(200):
        page.keyboard.press("Tab")
        if page.evaluate("s => !!document.activeElement?.matches(s)", selector):
            return True
    return False


def focus_survives_render(page, label, selector, start=None, change=None):
    """Tab to `selector`, wait for a render to replace that very node, and
    check that focus is on the replacement. `change` is page script that
    makes the markup really change, for a control whose renderer skips a
    redraw that would change nothing (the target picker)."""
    reached = tab_to(page, selector, start)
    check(f"{label}: reachable by Tab", reached)
    if not reached:
        return
    index = page.evaluate(FOCUSED_INDEX, selector)
    page.evaluate(MARK, [selector, index])
    if change:
        page.evaluate(change)
    replaced = wait_until(page, REPLACED, [selector, index])
    check(f"{label}: a render replaced the focused control", replaced,
          "the render never ran: something is holding it off")
    if replaced:
        check(f"{label}: focus is still on it after the render",
              page.evaluate(STILL_FOCUSED, [selector, index]),
              page.evaluate("() => { const e = document.activeElement;"
                            " return e.tagName + '.' + e.className; }"))


def card_journey(page, card, label, start, head=None, commands=None):
    """Every kind of focusable control a card repaints, on one card."""
    focus_survives_render(page, f"{label} fire", f'{card} [data-param-path="strike"] .live-event-send', start)
    focus_survives_render(page, f"{label} fire with no fields", f'{card} [data-param-path="ping"] .live-event-send', start)
    focus_survives_render(page, f"{label} event field toggle", f'{card} [data-param-path="strike"] [data-event-field][aria-pressed]', start)
    focus_survives_render(page, f"{label} toggle", f"{card} .live-toggle", start)
    focus_survives_render(page, f"{label} branch disclosure", f"{card} details.live-param-branch > summary", start)
    focus_survives_render(page, f"{label} overflow summary", f"{card} .live-card-overflow > summary", start)
    if head:
        # The picker redraws only when its markup changes; renaming the other
        # Seat changes its chip's label.
        focus_survives_render(page, f"{label} head disclosure", head, start,
                              change="() => ws.send('update_seat', {id: 2, name: `Sparks ${Date.now() % 1000}`})")
    if commands:
        focus_survives_render(page, f"{label} command disclosure", commands, start)
    # Send all lives inside the overflow menu; open it by keyboard first.
    summary = f"{card} .live-card-overflow > summary"
    if tab_to(page, summary, start):
        page.keyboard.press("Enter")
        focus_survives_render(page, f"{label} overflow menu item", f"{card} [data-replay-live]", summary)
        page.locator(summary).press("Enter")

    # The generator: opening it is itself a re-render of the ∿ button.
    density = f'{card} .live-param[data-param-path="density"]'
    gen = f"{density} [data-gen-toggle]"
    check(f"{label} generator: reachable by Tab", tab_to(page, gen, start))
    page.keyboard.press("Enter")
    check(f"{label} generator: Enter opens the drawer and focus stays on ∿",
          wait_until(page, "s => document.querySelector(s)?.getAttribute('aria-expanded') === 'true'"
                     " && document.activeElement === document.querySelector(s)", gen))
    focus_survives_render(page, f"{label} generator", gen, start)
    drawer = f'{card} [data-gen-drawer]'
    focus_survives_render(page, f"{label} drawer kind tab", f'{drawer} [data-gen-kind-tab="lfo"]', gen)
    page.keyboard.press("Enter")
    # A checkbox keeps no draft a render could lose, so the render may replace
    # it, and the replacement takes focus (review M2).
    focus_survives_render(page, f"{label} drawer checkbox", f'{drawer} [data-param-lfo="free"]', gen)
    apply_button = f"{drawer} [data-gen-apply]"
    focus_survives_render(page, f"{label} drawer Apply", apply_button, gen)
    # A keyboard Apply: the automation shows, and focus stays on the button
    # the display just replaced.
    page.keyboard.press("Enter")
    automated = f"{card} .live-param.automated"
    check(f"{label} drawer: keyboard Apply shows the automation",
          wait_until(page, "s => document.querySelectorAll(s).length === 1", automated))
    check(f"{label} drawer: focus is still on Apply after the display changed",
          wait_until(page, "s => document.activeElement === document.querySelector(s)", apply_button),
          page.evaluate("() => document.activeElement.tagName + '.' + document.activeElement.className"))
    focus_survives_render(page, f"{label} drawer Stop", f"{drawer} [data-gen-stop]", apply_button)
    page.keyboard.press("Enter")
    check(f"{label} drawer: keyboard Stop clears the automation",
          wait_until(page, "s => document.querySelectorAll(s).length === 0", automated))
    check(f"{label} drawer: focus is still on Stop after the display changed",
          wait_until(page, "s => document.activeElement === document.querySelector(s)", f"{drawer} [data-gen-stop]"))


def editor_journey(page):
    """Patch Edit's controls (review M1). The editor repaints #editor-params from
    markup like a card does, so the same focus has to survive there. The render
    is driven directly: nothing here depends on a heartbeat's timing."""
    host = "#editor-params"
    page.wait_for_selector(f"{host} .live-param")

    def focus_survives_editor_render(label, selector, begin=None):
        reached = tab_to(page, selector, begin)
        check(f"{label}: reachable by Tab", reached)
        if not reached:
            return
        index = page.evaluate(FOCUSED_INDEX, selector)
        page.evaluate(MARK, [selector, index])
        page.evaluate("() => renderEditor()")
        check(f"{label}: a render replaced the focused control",
              page.evaluate(REPLACED, [selector, index]))
        check(f"{label}: focus is still on it after the render",
              page.evaluate(STILL_FOCUSED, [selector, index]),
              page.evaluate("() => { const e = document.activeElement;"
                            " return e.tagName + '.' + e.className; }"))

    begin = "#editor-master"
    focus_survives_editor_render("Patch Edit toggle", f"{host} .live-toggle", begin)
    gen = f'{host} .live-param[data-param-path="density"] [data-gen-toggle]'
    check("Patch Edit generator: reachable by Tab", tab_to(page, gen, begin))
    page.keyboard.press("Enter")
    check("Patch Edit generator: Enter opens the drawer",
          wait_until(page, "s => document.querySelector(s)?.getAttribute('aria-expanded') === 'true'"
                     " && document.activeElement === document.querySelector(s)", gen))
    focus_survives_editor_render("Patch Edit generator", gen, begin)
    drawer = f"{host} [data-gen-drawer]"
    focus_survives_editor_render("Patch Edit drawer kind tab", f'{drawer} [data-gen-kind-tab="lfo"]', gen)
    focus_survives_editor_render("Patch Edit drawer checkbox", f'{drawer} [data-param-lfo="free"]', gen)
    focus_survives_editor_render("Patch Edit drawer Apply", f"{drawer} [data-gen-apply]", gen)
    focus_survives_editor_render("Patch Edit drawer Stop", f"{drawer} [data-gen-stop]", gen)


def pointer_click_leaves_renders_running(page, card):
    """A mouse-clicked event-field toggle stays focused. It must not hold the
    card's render off for as long as it does (bug-1-slider-drag's shape)."""
    field = f'{card} [data-param-path="strike"] [data-event-field][aria-pressed]'
    page.locator(field).click()
    page.evaluate("s => { document.querySelector(s).dataset.focusProbe = '1'; }", field)
    check("a mouse-clicked event field toggle does not hold renders off",
          wait_until(page, "s => !document.querySelector(s)?.dataset.focusProbe", field))
    page.evaluate("() => document.activeElement?.blur()")


def pointer_focus_shows_no_ring(page, card):
    """A mouse click leaves the button focused, as a browser does. The render
    that replaces it hands focus on without a keyboard focus ring appearing."""
    button = f'{card} [data-param-path="ping"] .live-event-send'
    page.locator(button).click()
    page.evaluate("s => { document.querySelector(s).dataset.focusProbe = '1'; }", button)
    replaced = wait_until(page, "s => { const e = document.querySelector(s);"
                          " return !!e && !e.dataset.focusProbe; }", button)
    check("a mouse-clicked button is replaced by a render", replaced)
    check("focus follows it, with no keyboard focus ring",
          page.evaluate("s => { const e = document.querySelector(s);"
                        " return document.activeElement === e && !e.matches(':focus-visible'); }",
                        button))
    page.evaluate("() => document.activeElement?.blur()")


def editor_phase(browser):
    """Patch Edit needs the supervisor in edit mode: a server with no engine and
    no fleet, on its own fixture and private ports."""
    with tempfile.TemporaryDirectory(prefix="bopos-editor-focus-") as temp:
        state_path = make_fixture(temp)
        http_port = free_port(socket.SOCK_STREAM)
        listen_port = free_port(socket.SOCK_DGRAM)
        send_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        log = open(os.path.join(temp, "editor-server.log"), "w", encoding="utf-8")
        server = None
        try:
            server = launch_dashboard([
                sys.executable, os.path.join(REPO, "dashboard", "server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(listen_port), "--send-port", str(send_port),
                "--osc-target", "127.0.0.1", "--data-dir", data_root(state_path),
                "--assets-dir", os.path.join(temp, "assets"),
                "--patches-dir", os.path.join(temp, "patches"),
                "--public-url", base_url, "--input-port", "0", "--stream-port", "0",
                "--sim-no-engine", "--sim-audio-backend", "none",
            ], cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            page = browser.new_page(viewport={"width": 1440, "height": 1200})
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("dialog", lambda dialog: dialog.accept())
            page.goto(base_url + "#patches")
            page.wait_for_selector("#ws-status.online", state="attached")
            page.wait_for_selector("#patch-list .patch-item")
            page.click("#patch-list .patch-item")
            page.click("#patch-edit")
            page.wait_for_function(
                "() => installation.editor?.active === true"
                " && document.querySelector('#editor-params .live-param')")
            editor_journey(page)
            check("Patch Edit: no page errors", not errors, repr(errors[:3]))
            page.close()
        finally:
            stop_process(server)
            log.close()


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-control-focus-") as temp:
        state_path = make_fixture(temp)
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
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
                "--hb-interval", "0.4", "--boot-secs", "0.2",
                "--patches-dir", patches, "--assets-dir", assets,
                "--manifest", os.path.join(patches, "alpha", "bopos.patch.json"),
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)

                control = browser.new_page(viewport={"width": 1440, "height": 1200})
                control.set_default_timeout(12000)
                errors = []
                control.on("pageerror", lambda error: errors.append(str(error)))
                control.add_init_script(
                    "if (!sessionStorage.getItem('seeded')) {"
                    " sessionStorage.setItem('seeded', '1');"
                    " localStorage.setItem('bopos.control.cards',"
                    " JSON.stringify({version: 1, targets: ['all', '1']})); }")
                control.goto(base_url + "#control")
                host = "#control-column-host"
                seat = f'{host} .live-card[data-live-scope="seat"][data-live-id="1"]'
                control.wait_for_selector(f"{seat} input[data-live-param]")
                control.wait_for_timeout(700)
                card_journey(control, seat, "Control Seat card", "#control-add-column",
                             head=f"{host} .target-picker > summary")
                pointer_click_leaves_renders_running(control, seat)
                pointer_focus_shows_no_ring(control, seat)
                control.close()

                remote = browser.new_page(viewport={"width": 1024, "height": 900})
                remote.set_default_timeout(12000)
                remote.on("pageerror", lambda error: errors.append(str(error)))
                remote.goto(base_url + "/facilitator")
                rseat = '.live-card[data-live-scope="seat"][data-live-id="1"]'
                remote.wait_for_selector(f"{rseat} input[data-live-param]")
                remote.wait_for_timeout(700)
                card_journey(remote, rseat, "Remote Seat card", None,
                             commands=f"{rseat} details.device-commands > summary")
                focus_survives_render(remote, "Remote Seat card identify dot",
                                      f"{rseat} .dot-identify")
                remote.close()
                editor_phase(browser)
                browser.close()
                check("no page errors", not errors, repr(errors[:3]))
        finally:
            stop_process(fleet)
            stop_process(server)
            server_log.close()
            fleet_log.close()

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed.")
        sys.exit(1)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
