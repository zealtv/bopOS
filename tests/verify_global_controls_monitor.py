#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""Verify master and MUTE ALL stay visible in the dashboard header.

Master and mute keep one home across tabs, themes, viewport widths and dock
sizes. Event lead lives on the Settings tab and the Monitor has no Globals tab
(even for a layout saved while it had one); Control and Show do not grow copies.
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

from playwright.sync_api import sync_playwright

sys.dont_write_bytecode = True
ROOT = os.path.realpath(os.path.dirname(__file__))
while not os.path.isfile(os.path.join(ROOT, "tools", "simfleet.py")):
    parent = os.path.dirname(ROOT)
    if parent == ROOT:
        raise SystemExit("cannot locate bopOS repository")
    ROOT = parent

FAILURES = []
RESERVED = set()
UID = "02:53:49:4d:00:01"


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


PARAMS = [{"name": "gain", "kind": "float", "min": 0, "max": 1,
           "default": .5, "dashboard": True}]


def write_fixture(temp):
    patches = os.path.join(temp, "patches")
    assets = os.path.join(temp, "assets")
    patch = os.path.join(patches, "alpha")
    os.makedirs(patch)
    os.makedirs(assets)
    with open(os.path.join(patch, "main.bin"), "wb") as target:
        target.write(b"global-controls")
    manifest = os.path.join(patch, "bopos.patch.json")
    with open(manifest, "w", encoding="utf-8") as target:
        json.dump({"engine": "test", "entrypoint": "main.bin",
                   "params": PARAMS, "caps": [], "slots": []}, target)
    state_path = str(project_path(temp))
    os.makedirs(os.path.join(os.path.dirname(state_path), "shows"))
    with open(os.path.join(os.path.dirname(state_path), "shows", "Show.json"), "w",
              encoding="utf-8") as target:
        json.dump({"name": "Journey", "items": [
            {"kind": "step", "uid": "aaaa1111", "alias": "One",
             "duration_s": 5, "messages": [], "then_actions": []}]}, target)
    with open(state_path, "w", encoding="utf-8") as target:
        json.dump({
            "schema": 1, "name": "Global controls rig",
            "master": 1.0, "event_lead_ms": 500,
            "fleet_patch": {"name": "alpha", "fingerprint": "a" * 64,
                            "staged_at": time.time()},
            "seats": {"1": {"id": 1, "name": "Finn", "positions": [[1, 1]],
                            "bound": UID, "params": {"gain": .5}}},
        }, target)
    return state_path, patches, assets, manifest


MONITOR_TABS = ["out", "in", "send", "reports", "system", "modules"]


def open_monitor(page):
    """A Monitor tab in the collapsed dock header opens the dock."""
    page.click('[data-monitor-tab="system"]')
    page.wait_for_selector('#monitor-panel-system', state="visible")


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-global-controls-") as temp:
        state_path, patches, assets, manifest = write_fixture(temp)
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
                sys.executable, os.path.join(ROOT, "dashboard", "server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(listen_port),
                "--input-port", "0", "--stream-port", "0",
                "--send-port", str(send_port),
                "--osc-target", "127.0.0.1", "--data-dir", data_root(state_path),
                "--assets-dir", assets, "--patches-dir", patches,
                "--public-url", base_url,
            ], cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            fleet = subprocess.Popen([
                sys.executable, os.path.join(ROOT, "tools", "simfleet.py"),
                "--devices", "1", "--target", "127.0.0.1",
                "--report-port", str(listen_port),
                "--cmd-port", str(send_port), "--hb-interval", "0.3",
                "--boot-secs", "0.2", "--manifest", manifest,
                "--patches-dir", patches, "--assets-dir", assets,
            ], cwd=ROOT, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440,
                                                  "height": 1100})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online")
                page.wait_for_selector("#monitor-dock")
                page.wait_for_function(
                    "uids => uids.every(uid => installation.devices?.[uid]?.online)",
                    arg=[UID])

                # One header home, with no copies on other surfaces.
                check("MUTE ALL lives in the app header",
                      page.locator("header #mute-all").count() == 1)
                check("master lives in the app header",
                      page.locator("header #master-control").count() == 1)
                check("Control has no global audio copies",
                      page.locator("#tab-control #master, #tab-control #mute-all").count() == 0)
                check("global controls have unique ids",
                      all(page.locator("#" + name).count() == 1 for name in
                          ("master", "master-out", "mute-all", "event-lead-ms", "theme-select")))
                page.click("#tab-button-show")
                page.wait_for_selector(".show-transport-strip")
                check("the Show transport carries no global control copies",
                      page.locator(".show-transport-strip input[type=number], "
                                   ".show-transport-strip #master, "
                                   ".show-transport-strip #mute-all").count() == 0)
                check("no stray event-lead control survives the relocation",
                      page.locator("#show-event-lead").count() == 0)
                check("event lead lives on the Settings tab",
                      page.locator("#tab-settings #event-lead-ms").count() == 1
                      and page.locator("#monitor-dock #event-lead-ms").count() == 0)
                check("the Monitor has no Globals tab or panel",
                      page.locator('[data-monitor-tab="globals"], '
                                   '[data-monitor-panel="globals"]').count() == 0
                      and page.locator("#monitor-dock #master, #monitor-dock #mute-all").count() == 0)
                shown = page.evaluate(
                    "() => [...document.querySelectorAll('[data-monitor-tab]')]"
                    ".map(button => button.dataset.monitorTab)")
                check("the Monitor tab strip is the six that remain",
                      shown == MONITOR_TABS, repr(shown))
                check("MUTE ALL keeps its danger affordance",
                      "danger" in (page.locator("#mute-all")
                                   .get_attribute("class") or ""))

                open_monitor(page)
                check("the Monitor opens from its collapsed tab strip",
                      page.locator("#monitor-panel-system").is_visible())

                # --- and they still work
                page.locator("#master").evaluate(
                    "(element) => { element.value = '0.4';"
                    " element.dispatchEvent(new Event('change', {bubbles:true})); }")
                page.wait_for_function("() => Math.abs(master - .4) < 1e-6")
                readout = page.locator("#master-out").evaluate(
                    "element => element.value")
                check("the relocated master fader still sets master",
                      readout == "40%", repr(readout))

                page.click("#tab-button-settings")
                page.wait_for_selector("#tab-settings:not([hidden])")
                page.locator("#event-lead-ms").fill("250")
                page.locator("#event-lead-ms").dispatch_event("change")
                page.wait_for_function(
                    "() => installation.event_lead_ms === 250")
                check("event lead on Settings still sets the lead time", True)
                page.reload()
                page.wait_for_selector("#ws-status.online", state="attached")
                page.wait_for_selector("#tab-settings:not([hidden])")
                page.wait_for_function(
                    "() => document.getElementById('event-lead-ms').value === '250'")
                check("the event lead persists after a reload",
                      page.locator("#event-lead-ms").input_value() == "250")
                page.locator("#event-lead-ms").fill("99999")
                page.locator("#event-lead-ms").dispatch_event("change")
                page.wait_for_function(
                    "() => installation.event_lead_ms === 10000")
                check("an out-of-range lead clamps to 10000 ms",
                      page.locator("#event-lead-ms").input_value() == "10000")
                page.locator("#event-lead-ms").fill("250")
                page.locator("#event-lead-ms").dispatch_event("change")
                page.wait_for_function("() => installation.event_lead_ms === 250")

                page.locator("#mute-all").click()
                page.wait_for_function("() => installation.muted === true")
                check("the relocated MUTE ALL still mutes",
                      page.locator("#mute-all").inner_text() == "MUTED — UNMUTE",
                      page.locator("#mute-all").inner_text())

                # --- a muted fleet is never invisible
                page.click("[data-monitor-collapse]")
                page.wait_for_selector("#monitor-dock.is-collapsed")
                check("the collapsed dock hides the Monitor panels",
                      not page.locator("#monitor-panel-system").is_visible())
                # Geometry and real pointer clicks, including tabs scrolled beneath Remote.
                tabs = ("show", "control", "seats", "devices", "patches", "assets", "osc", "settings")
                for theme in ("light", "dark"):
                    page.evaluate("document.documentElement.dataset.theme = '" + theme + "'")
                    for width, viewport_height in ((1440, 900), (768, 1024), (834, 1112),
                                                    (1024, 768), (390, 844), (844, 390)):
                        page.set_viewport_size({"width": width, "height": viewport_height})
                        viewport = f"{width}x{viewport_height}"
                        for tab in tabs:
                            page.locator("#tab-button-" + tab).scroll_into_view_if_needed()
                            page.click("#tab-button-" + tab)
                            result = page.evaluate("""() => {
                              const visible = id => {
                                const e = document.getElementById(id), r = e.getBoundingClientRect();
                                return r.width > 0 && r.left >= 0 && r.right <= innerWidth
                                  && r.top >= 0 && r.bottom <= innerHeight
                                  && document.elementFromPoint(r.x+r.width/2, r.y+r.height/2) === e;
                              };
                              return visible('master') && visible('mute-all')
                                && document.getElementById('mute-all').classList.contains('active');
                            }""")
                            check(f"{theme} {viewport}: {tab} is reachable with mute and master visible", result)
                        check(f"{theme} {viewport}: no horizontal page overflow",
                              page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                        # Touch target: the slider's box is at least the dashboard's 24px
                        # control height, and a press at its top and bottom edge moves it.
                        page.evaluate("window.scrollTo(0, 0)")
                        page.wait_for_timeout(50)
                        slider = page.locator("#master").bounding_box()
                        check(f"{theme} {viewport}: master slider hit area is at least 24px high",
                              slider["height"] >= 24, f"{slider['height']:.1f}px")
                        centre = slider["y"] + slider["height"] / 2
                        for edge, y in (("top", centre - 11.5), ("bottom", centre + 11.5)):
                            page.locator("#master").evaluate(
                                "e => { e.value = '1'; e.dispatchEvent(new Event('input', {bubbles:true})); }")
                            x = slider["x"] + slider["width"] * 0.2
                            hit = page.evaluate(
                                "([x, y]) => document.elementFromPoint(x, y) === document.getElementById('master')",
                                [x, y])
                            page.mouse.click(x, y)
                            moved = page.locator("#master").evaluate("e => +e.value")
                            check(f"{theme} {viewport}: a press 11.5px {'above' if edge == 'top' else 'below'} the slider's centre moves it",
                                  hit and moved < 0.5, f"hit={hit} value={moved}")
                        page.locator("#master").evaluate(
                            "e => { e.value = '0.4'; e.dispatchEvent(new Event('change', {bubbles:true})); }")
                        if 561 <= width <= 1100:
                            check(f"{theme} {viewport}: tablet audio stays capped and right-aligned",
                                  page.locator('#global-controls').evaluate("""e => {
                                    const r = e.getBoundingClientRect();
                                    return r.width <= 390 && Math.abs(r.right - (innerWidth - 16)) <= 1;
                                  }"""))
                        if width == 390 or viewport_height <= 500:
                            check(f"{theme} {viewport}: audio controls have their own final row",
                                  page.evaluate("""() => {
                                    const r = id => document.getElementById(id).getBoundingClientRect();
                                    const a = r('global-controls');
                                    return ['project-bar', 'execution-target', 'performance-toggle', 'ws-status']
                                      .every(id => { const b = r(id); return b.bottom <= a.top; });
                                  }"""))
                        # Long document content must be reachable above all three dock heights.
                        page.click("#tab-button-settings")
                        page.locator("#tab-settings").evaluate("e => e.style.minHeight = '1800px'")
                        open_height = min(320, int(viewport_height * .55))
                        grown_height = min(open_height + 140, int(viewport_height * .55))
                        for height in dict.fromkeys((45, open_height, grown_height)):
                            if height == open_height:
                                page.click('[data-monitor-collapse]')
                                page.locator('.monitor-resize').focus()
                                for _ in range(20):
                                    page.keyboard.press('ArrowDown')
                                for _ in range(7):
                                    page.keyboard.press('ArrowUp')
                            if height == grown_height and grown_height > open_height:
                                page.locator('.monitor-resize').focus()
                                for _ in range(7):
                                    page.keyboard.press('ArrowUp')
                            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                            page.wait_for_timeout(80)
                            check(f"{theme} {viewport}: content clears dock at {height}px",
                                  page.evaluate("""expectedHeight => {
                                    const dock = document.getElementById('monitor-dock');
                                    const panel = document.getElementById('tab-settings').getBoundingClientRect();
                                    return Math.abs(dock.getBoundingClientRect().height - expectedHeight) <= 1
                                      && panel.bottom <= dock.getBoundingClientRect().top + 1
                                      && Math.abs(parseFloat(getComputedStyle(document.body).paddingBottom)
                                        - dock.getBoundingClientRect().height) <= 1
                                      && getComputedStyle(dock).boxShadow === 'none';
                                  }""", height))
                            check(f"{theme} {viewport}: master and mute stay visible when scrolled",
                                  page.evaluate("""() => ['master', 'mute-all'].every(id => {
                                    const e = document.getElementById(id), r = e.getBoundingClientRect();
                                    return r.top >= 0 && r.bottom < innerHeight
                                      && document.elementFromPoint(r.x+r.width/2, r.y+r.height/2) === e;
                                  })"""))
                            if width <= 560 or viewport_height <= 500:
                                check(f"{theme} {viewport}: only audio and tabs remain pinned",
                                      page.evaluate("""() => {
                                        const r = id => document.getElementById(id).getBoundingClientRect();
                                        const tabs = document.querySelector('.primary-tabs').getBoundingClientRect();
                                        return r('global-controls').bottom <= tabs.top
                                          && tabs.bottom <= 90
                                          && ['project-bar', 'execution-target', 'performance-toggle', 'ws-status']
                                            .every(id => r(id).bottom <= 0);
                                      }"""))
                        page.click('[data-monitor-collapse]')
                        page.locator("#tab-settings").evaluate("e => e.style.minHeight = ''")
                        page.evaluate("window.scrollTo(0, 0)")
                page.click('#mute-all')
                page.wait_for_function("() => installation.muted === false")
                check("header MUTE ALL unmutes while the dock is collapsed",
                      not page.locator('#mute-all').evaluate("e => e.classList.contains('active')"))

                # --- Monitor persistence
                open_monitor(page)
                page.reload()
                page.wait_for_selector("#ws-status.online")
                page.wait_for_selector("#monitor-panel-system", state="attached")
                check("the Monitor tab selection survives a reload",
                      page.locator('[data-monitor-tab="system"]')
                      .get_attribute("aria-selected") == "true")

                # --- a layout saved while the Globals tab existed loads cleanly
                old_layouts = {
                    "globals active, first of one pane": {
                        "collapsed": False, "active": "globals", "height": 320,
                        "panes": {"left": ["globals"] + MONITOR_TABS, "right": []},
                        "activeByPane": {"left": "globals", "right": None},
                        "splitRatio": 50},
                    "globals alone in the left pane of a split": {
                        "collapsed": False, "active": "globals", "height": 320,
                        "panes": {"left": ["globals"], "right": ["in", "send"]},
                        "activeByPane": {"left": "globals", "right": "in"},
                        "splitRatio": 50},
                }
                for label, saved in old_layouts.items():
                    page.evaluate(
                        "saved => localStorage.setItem('bopos.monitor.v1', JSON.stringify(saved))",
                        saved)
                    errors.clear()
                    page.reload()
                    page.wait_for_selector("#ws-status.online")
                    page.wait_for_selector("#monitor-dock")
                    shown = page.evaluate(
                        "() => [...document.querySelectorAll('[data-monitor-tab]')]"
                        ".map(button => button.dataset.monitorTab)")
                    check(f"old layout ({label}): no Globals tab, the other six remain",
                          "globals" not in shown and sorted(shown) == sorted(MONITOR_TABS),
                          repr(shown))
                    check(f"old layout ({label}): the dock shows a live panel",
                          page.locator("#monitor-dock .monitor-panel:visible").count() >= 1)
                    check(f"old layout ({label}): no page errors", not errors, repr(errors))
                    page.locator('[data-monitor-tab="out"]').first.click()
                    stored = page.evaluate("localStorage.getItem('bopos.monitor.v1')")
                    check(f"old layout ({label}): the next save drops Globals",
                          "globals" not in (stored or ""), stored)

                check("no page errors during the journey", not errors,
                      repr(errors))
                browser.close()
        finally:
            stop(fleet)
            stop(server)
            server_log.close()
            fleet_log.close()

    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed:")
        for failure in FAILURES:
            print(f"  - {failure}")
        return 1
    print("all global-control checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
