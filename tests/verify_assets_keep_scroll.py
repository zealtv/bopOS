#!/usr/bin/env python3
"""Assets tab: fleet traffic during a transfer doesn't pull the page back.

Every device message re-renders the whole dashboard, many times a second
with a fleet online and more while an asset transfer runs. The Assets tab
rebuilt its target picker and its host catalog each time and gave focus back
with a plain `focus()`, which scrolls the focused control into view. So after
a click on a target chip, or on a catalog row's button, the operator couldn't
scroll down to the bottom of the host catalog: every heartbeat pulled the
page back to that control (Bob, 2026-12-19: the tab "kept reloading").

A real dashboard and simfleet on private ports, a long host catalog, a send
to All running. Checks: the page stays at the bottom of the catalog with
focus on the All chip, and with focus on a catalog row's button; focus is
still on that control afterwards; a render that changes nothing keeps the
picker's chips and the catalog's rows (no rebuild); no page errors.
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
DEVICES = 8
UIDS = [f"02:53:49:4d:00:{n:02x}" for n in range(1, DEVICES + 1)]
SLOTS = [f"slot-{n:02d}" for n in range(14)]
WATCH_SECONDS = 3.0

# Records every fall of the page's scroll position, frame by frame.
WATCH = """() => {
  window.__drops = []; window.__watching = true;
  let last = scrollY;
  const tick = () => {
    if (!window.__watching) return;
    if (scrollY < last - 40) window.__drops.push([Math.round(last), Math.round(scrollY)]);
    last = scrollY;
    requestAnimationFrame(tick);
  };
  tick();
}"""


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


def hold_bottom(page, focus_js):
    """Focus a control, scroll to the bottom, watch; return (drops, focus kept, renders)."""
    page.evaluate("() => scrollTo(0, 0)")
    page.evaluate(focus_js)
    page.evaluate("() => scrollTo(0, document.documentElement.scrollHeight)")
    page.evaluate(WATCH)
    renders = renders_seen(page, WATCH_SECONDS)
    page.evaluate("() => { window.__watching = false; }")
    drops = page.evaluate("() => window.__drops")
    return drops, renders


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-assets-scroll-") as temp:
        state_path = str(project_path(temp))
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
        os.makedirs(patches)
        for slot in SLOTS:
            os.makedirs(os.path.join(assets, slot))
            with open(os.path.join(assets, slot, "a.bin"), "wb") as target:
                target.write(os.urandom(4000))
        seats = {str(n + 1): {"id": n + 1, "name": f"Seat {n + 1}", "positions": [[n + 1, 1]],
                              "params": {}, "bound": uid} for n, uid in enumerate(UIDS)}
        with open(state_path, "w", encoding="utf-8") as target:
            json.dump({"schema": 1, "name": "Assets scroll rig", "seats": seats}, target)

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
                "--public-url", base_url,
            ], cwd=REPO, stdout=server_log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            # Slow fetches keep the queue running for the whole journey.
            fleet = subprocess.Popen([
                sys.executable, os.path.join(REPO, "tools", "simfleet.py"),
                "--devices", str(DEVICES), "--target", "127.0.0.1",
                "--report-port", str(listen_port), "--cmd-port", str(send_port),
                "--hb-interval", "0.3", "--boot-secs", "1", "--fetch-seconds", "30",
                "--assets-dir", assets, "--patches-dir", patches,
                "--state-dir", os.path.join(temp, "fleet-state"),
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 700})
                page.set_default_timeout(20000)
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on("dialog", lambda dialog: dialog.accept())
                page.goto(base_url + "#assets")
                page.wait_for_selector("#ws-status.online", state="attached")
                page.wait_for_function(
                    "uids => uids.every(uid => Array.isArray(installation.devices?.[uid]?.assets))",
                    arg=UIDS)
                page.wait_for_selector("#initial-loading", state="hidden")
                page.wait_for_selector(f'#tab-assets:not([hidden]) #asset-catalog [data-slot="{SLOTS[-1]}"]')

                # Start a send to All, and keep it running.
                page.click(f'#asset-catalog [data-slot="{SLOTS[0]}"] [data-asset-action="send-all"]')
                check("a send to All is running",
                      page.wait_for_function(
                          "() => (assetQueue.jobs || []).some(job => job.state === 'running')",
                          timeout=15000) is not None)
                check("the page scrolls: the catalog runs below the fold",
                      page.evaluate("() => document.documentElement.scrollHeight - innerHeight") > 300)

                # 1. Focus on the All chip at the top of the tab, as a click leaves it.
                chip = '#asset-target-host [data-target-toggle="all"]'
                drops, renders = hold_bottom(page, f"() => document.querySelector('{chip}').focus()")
                check("fleet traffic re-rendered the page while the page was held", renders >= 5, renders)
                check("the page stays at the bottom with focus on a target chip", not drops, drops[:5])
                check("focus is still on the All chip",
                      page.evaluate(f"() => document.activeElement === document.querySelector('{chip}')"))

                # 2. Focus on a catalog row's button near the top of the catalog.
                button = f'#asset-catalog [data-slot="{SLOTS[1]}"] [data-asset-action]'
                drops, renders = hold_bottom(page, f"() => document.querySelector('{button}').focus()")
                check("the page stays at the bottom with focus on a catalog row's button", not drops, drops[:5])
                check("focus is still on that row's button",
                      page.evaluate(f"() => document.activeElement === document.querySelector('{button}')"))

                # 3. A render that changes nothing keeps the elements it drew.
                kept = page.evaluate(f"""() => {{
                  const chip = document.querySelector('{chip}');
                  const row = document.querySelector('#asset-catalog [data-slot="{SLOTS[-1]}"]');
                  for (let i = 0; i < 5; i++) render();
                  return {{chip: chip.isConnected, row: row.isConnected}};
                }}""")
                check("an unchanged render keeps the picker's chips", kept["chip"])
                check("an unchanged render keeps the catalog's rows", kept["row"])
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
