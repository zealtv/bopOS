#!/usr/bin/env python3
"""The Seats points view on a real dashboard with private ports.

An outside app sends `/pt` frames to the input port and the Seats map shows
the points moving, with the driver named; Seats editing pauses, Take over
works once the sender has been quiet, and a Show step's point shows up as
Show driving. Checked at desktop and phone width.
"""
from dashboard_process import launch_dashboard
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from pythonosc.udp_client import SimpleUDPClient

sys.dont_write_bytecode = True
from project_fixture import data_root, project_path
from verify_manifest_param_visibility import FAILURES, ROOT, check, free_port, stop, wait_http


def make_fixture(root):
    root = Path(root)
    patches, assets = root / "patches", root / "assets"
    patch = patches / "alpha"
    patch.mkdir(parents=True)
    assets.mkdir()
    (patch / "main.bin").write_bytes(b"seats-points")
    (patch / "bopos.patch.json").write_text(json.dumps(
        {"engine": "test", "entrypoint": "main.bin", "params": [], "events": [],
         "caps": [], "slots": []}))
    state = {"schema": 1, "name": "Seats points",
             "fleet_patch": {"name": "alpha", "fingerprint": "a" * 64},
             "groups": {}, "next_group_id": 1, "seats": {}, "device_registry": {}}
    show = {"schema": 1, "name": "points", "items": [{
        "kind": "step", "uid": "11111111", "alias": "pt", "messages": [{
            "kind": "osc", "uid": "aaaaaaaa", "alias": "pt", "address": "/pt",
            "args": [{"type": "i", "value": 5}, {"type": "f", "value": 2.0},
                     {"type": "f", "value": 3.0}, {"type": "f", "value": 1.5},
                     {"type": "i", "value": 1}],
            "target": ["all"]}],
        "duration_s": 1, "play_count": 1, "then_actions": [{"type": "stop"}]}]}
    state_path = project_path(root)
    show_path = state_path.parent / "shows" / "Show.json"
    show_path.parent.mkdir()
    state_path.write_text(json.dumps(state))
    show_path.write_text(json.dumps(show))
    return state_path, patches, assets


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-seats-points-") as temporary:
        state_path, patches, assets = make_fixture(temporary)
        http_port = free_port(socket.SOCK_STREAM)
        input_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        log_path = Path(temporary) / "server.log"
        log = log_path.open("w", encoding="utf-8")
        server = None
        try:
            server = launch_dashboard([
                sys.executable, str(Path(ROOT) / "dashboard" / "server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(free_port(socket.SOCK_DGRAM)),
                "--stream-port", str(free_port(socket.SOCK_DGRAM)),
                "--send-port", str(free_port(socket.SOCK_DGRAM)),
                "--input-port", str(input_port), "--osc-target", "127.0.0.1",
                "--data-dir", data_root(state_path),
                "--assets-dir", str(assets), "--patches-dir", str(patches),
                "--public-url", base_url, "--sim-no-engine",
            ], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            outside = SimpleUDPClient("127.0.0.1", input_port)

            def stream(seconds, x0):
                """qtable's shape: one full frame of two points at 25 Hz."""
                end, step = time.monotonic() + seconds, 0
                while time.monotonic() < end:
                    x = x0 + 0.05 * step
                    outside.send_message("/pt", [2, 7, x, 2.0, 1.0, 1, 8, 9.0 - x, 5.0, 1.0, 1])
                    step += 1
                    time.sleep(0.04)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 1000})
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online", state="attached")
                page.wait_for_selector("#initial-loading", state="hidden")
                page.click("#tab-button-seats")
                page.wait_for_selector("#point-driver", state="visible")

                def driver():
                    return page.locator("#point-driver").get_attribute("data-driver")

                def wait(expression, label, **arg):
                    try:
                        page.wait_for_function(expression, timeout=6000, **arg)
                        check(label, True)
                    except Exception as error:  # a regression must not hang the run
                        check(label, False, str(error)[:200])

                # ---- Seats drives: two authored points ---------------------
                for point_id, x in ((0, 2.0), (1, 4.0)):
                    page.evaluate("([i, x]) => ws.send('set_point', {point: {id: i, x, y: 3, r: 2, falloff: 1}})",
                                  [point_id, x])
                wait("() => document.querySelectorAll('#spatial [data-point-id]').length === 2",
                     "Seats shows its two authored points")
                check("Seats drives by default", driver() == "seats"
                      and page.locator("#point-driver-name").inner_text() == "Seats")
                check("no Take over while Seats drives", page.locator("#point-take-over").is_hidden())

                # ---- an outside app drives ---------------------------------
                stream(0.8, 1.0)
                wait("() => document.querySelector('#point-driver').dataset.driver === 'input'",
                     "an outside /pt stream makes Input the driver")
                wait("() => document.querySelectorAll('#spatial [data-observed-id]').length === 2",
                     "the map draws the two observed points")
                check("the driver line names the sender and counts the points",
                      "Input 127.0.0.1" in page.locator("#point-driver-name").inner_text()
                      and "2 points" in page.locator("#point-driver-detail").inner_text(),
                      page.locator("#point-driver").inner_text())
                check("authored points leave the map", page.locator("#spatial [data-point-id]").count() == 0)
                check("observed points can't be dragged (no data-point-id)",
                      page.locator("#spatial .spatial-point.observed[data-point-id]").count() == 0)
                check("Seats points paused shows", page.locator("#point-driver-paused").is_visible())
                check("Add point, the list and the editor stop responding",
                      all(page.locator(f"#{i}").get_attribute("inert") is not None
                          for i in ("point-add", "point-list", "point-editor")))
                check("Take over waits while the sender is sending",
                      page.locator("#point-take-over").is_disabled())
                first = page.locator('#spatial [data-observed-id="7"]').get_attribute("transform")
                stream(0.4, 3.0)
                page.wait_for_timeout(250)
                second = page.locator('#spatial [data-observed-id="7"]').get_attribute("transform")
                check("the observed point moves with the stream", first != second, f"{first} -> {second}")

                # ---- editing refused server-side, from any browser ----------
                page.evaluate("() => ws.send('set_point', {point: {id: 3, x: 1, y: 1, r: 1, falloff: 1}})")
                page.evaluate("() => ws.send('clear_point', {id: 0})")
                page.evaluate("() => ws.send('take_over_points', {})")
                stream(0.4, 5.0)
                check("a refused edit and an early Take over change nothing", driver() == "input")

                # ---- quiet after 2 s, then Take over -----------------------
                wait("() => /quiet since/.test(document.querySelector('#point-driver-detail').textContent)",
                     "two seconds of silence reads quiet since")
                check("the quiet line says the points are held",
                      "2 points held" in page.locator("#point-driver-detail").inner_text(),
                      page.locator("#point-driver-detail").inner_text())
                wait("() => !document.querySelector('#point-take-over').disabled",
                     "Take over enables once the sender is quiet")
                page.click("#point-take-over")
                wait("() => document.querySelector('#point-driver').dataset.driver === 'seats'",
                     "Take over makes Seats the driver")
                wait("() => document.querySelectorAll('#spatial [data-point-id]').length === 2",
                     "the authored points are back on the map")
                ids = page.locator("#spatial [data-point-id]").evaluate_all(
                    "els => els.map(e => e.dataset.pointId).sort()")
                check("exactly the authored set, no refused point 3", ids == ["0", "1"], repr(ids))
                check("no observed points remain", page.locator("#spatial [data-observed-id]").count() == 0)
                check("editing resumes", page.locator("#point-add").get_attribute("inert") is None
                      and page.locator("#point-driver-paused").is_hidden())

                # ---- a Show step's point -----------------------------------
                page.evaluate("() => ws.send('step_start', {uid: '11111111'})")
                wait("() => document.querySelector('#point-driver').dataset.driver === 'show'",
                     "a Show step's point makes Show the driver")
                wait("() => document.querySelector('#spatial [data-observed-id=\"5\"]') !== null",
                     "the step's point appears on the map")
                check("the driver line says Show", page.locator("#point-driver-name").inner_text() == "Show")
                wait("() => !document.querySelector('#point-take-over').disabled",
                     "Take over works at once after a Show step")
                page.click("#point-take-over")
                wait("() => document.querySelector('#point-driver').dataset.driver === 'seats'",
                     "Take over after a Show step returns Seats")

                # ---- phone width -------------------------------------------
                page.set_viewport_size({"width": 390, "height": 844})
                stream(0.6, 1.0)
                wait("() => document.querySelector('#point-driver').dataset.driver === 'input'",
                     "phone: the outside stream shows")
                box = page.evaluate("""() => {
                    const take = document.querySelector('#point-take-over').getBoundingClientRect();
                    const line = document.querySelector('#point-driver').getBoundingClientRect();
                    return {take: [take.left, take.right], line: [line.left, line.right],
                            width: document.documentElement.clientWidth,
                            scroll: document.documentElement.scrollWidth};
                }""")
                check("phone: the driver line and Take over fit the screen",
                      box["take"][0] >= 0 and box["take"][1] <= box["width"]
                      and box["line"][1] <= box["width"] + 1 and box["scroll"] <= box["width"], repr(box))
                check("no page errors", not errors, "; ".join(errors))
                browser.close()
        finally:
            stop(server)
            log.close()
        if FAILURES:
            print("\nserver log tail:\n", log_path.read_text(encoding="utf-8")[-4000:])
    if FAILURES:
        print("FAILED: " + "; ".join(FAILURES))
        return 1
    print("Seats points view checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
