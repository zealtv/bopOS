#!/usr/bin/env python3
"""Monitor sources on a real dashboard with private ports.

Real UDP to the input port lands under Incoming with its source and outcome;
/point goes on as /pt; a malformed /pt and a non-OSC packet say so; the Source
filter stops collecting; floats show six significant figures; the OSC tab
lists the point addresses. Device lines name a Simulation device `sim <name>`
(the virtual flag is set in the page: no engine runs here).
"""
from dashboard_process import launch_dashboard
import os
import socket
import subprocess
import sys
import tempfile

from playwright.sync_api import sync_playwright
from pythonosc.udp_client import SimpleUDPClient

sys.dont_write_bytecode = True
from project_fixture import data_root
from verify_manifest_param_visibility import FAILURES, ROOT, check, free_port, stop, wait_http
from verify_osc_tab import write_fixture

DEVICE = "02:53:49:4d:00:09"


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-monitor-sources-") as temp:
        state = write_fixture(temp)
        http_port = free_port(socket.SOCK_STREAM)
        input_port, listen_port = free_port(socket.SOCK_DGRAM), free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        server_log = open(os.path.join(temp, "server.log"), "w", encoding="utf-8")
        server = launch_dashboard([
            sys.executable, os.path.join(ROOT, "dashboard", "server.py"),
            "--host", "127.0.0.1", "--port", str(http_port),
            "--listen-port", str(listen_port),
            "--stream-port", str(free_port(socket.SOCK_DGRAM)),
            "--send-port", str(free_port(socket.SOCK_DGRAM)),
            "--sim-engine-port-base", str(free_port(socket.SOCK_DGRAM)),
            "--input-port", str(input_port), "--osc-target", "127.0.0.1",
            "--data-dir", data_root(state), "--assets-dir", os.path.join(temp, "assets"),
            "--patches-dir", os.path.join(temp, "patches"),
            "--sim-no-engine", "--sim-audio-backend", "none",
        ], cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
        try:
            wait_http(base_url, server)
            outside = SimpleUDPClient("127.0.0.1", input_port)
            device = SimpleUDPClient("127.0.0.1", listen_port)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online", state="attached")
                page.wait_for_selector("#initial-loading", state="hidden")
                device.send_message("/hb", [DEVICE, 1, "sim-test", 1, -50])
                page.wait_for_function("(uid) => !!installation.devices[uid]", arg=DEVICE)
                page.click('[data-monitor-tab="in"]')
                page.wait_for_function('ws.capture.directions.includes("in")')
                incoming = page.locator('[data-console="in"]')
                log = incoming.locator("[data-console-log]")
                page.wait_for_timeout(200)

                def shows(needle):
                    page.wait_for_function(
                        "([n]) => document.querySelector('[data-console=in] [data-console-log]').textContent.includes(n)",
                        arg=[needle])

                def lines():
                    return log.inner_text()

                outside.send_message("/all/trig/play", [3])
                shows("→ /all/e/trig/play")
                check("an accepted message leads with its input source and shows where it went",
                      "input 127.0.0.1" in lines() and "/all/trig/play" in lines(), lines())
                outside.send_message("/all/trig/play", [99])
                shows("clamped clip: 99 to 15")
                outside.send_message("/choir/gain", [0.5])
                shows("⚠ rejected: unknown target")
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as raw:
                    raw.sendto(b"not osc", ("127.0.0.1", input_port))
                shows("⚠ rejected: invalid OSC packet")
                check("a non-OSC packet gets its own line with the sender",
                      page.evaluate("""() => [...document.querySelectorAll('[data-console=in] .monitor-line')]
                        .some(l => l.textContent.includes('input 127.0.0.1') && l.textContent.includes('invalid OSC packet'))"""))

                outside.send_message("/point", [0, 5.48, 4.0, 3.0, 1])
                page.wait_for_timeout(400)
                check("points stay out of history until their chip is ticked",
                      "/point" not in lines(), lines())
                incoming.locator('[data-capture-class="points"]').check()
                page.wait_for_function('ws.capture.classes.includes("points")')
                page.wait_for_timeout(200)
                outside.send_message("/point", [0, 5.48, 4.0, 3.0, 1])
                shows("→ /pt")
                check("a /point message shows it went on as /pt, with floats at six figures",
                      "5.48" in lines() and "5.4800000" not in lines(), lines())
                outside.send_message("/pt", ["bad"])
                shows("⚠ not a point frame; sent on unchanged")

                # Source filter: Input stops collecting device lines.
                incoming.locator('[data-console-source="input"]').click()
                page.wait_for_function('JSON.stringify(ws.capture.sources) === \'["input"]\'')
                page.wait_for_timeout(200)
                device.send_message("/os/receipt-test", [DEVICE, "hidden-alpha"])
                page.wait_for_timeout(500)
                incoming.locator('[data-console-source="all"]').click()
                page.wait_for_function("ws.capture.sources.length === 0")
                page.wait_for_timeout(200)
                check("device lines sent while Input was chosen were never collected",
                      "hidden-alpha" not in lines(), lines())
                page.evaluate("(uid) => { installation.devices[uid].virtual = true; }", DEVICE)
                device.send_message("/os/receipt-test", [DEVICE, "shown-beta"])
                shows("shown-beta")
                beta = [l for l in lines().splitlines() if "shown-beta" in l][0]
                check("a Simulation device's line is labelled sim <name>", "sim " in beta, beta)

                page.click("#tab-button-osc")
                page.wait_for_selector("#osc-points .osc-row")
                check("the OSC tab's Points card lists /point and /point/clear",
                      "/point/clear" in page.locator("#osc-points").inner_text(),
                      page.locator("#osc-points").inner_text())
                check("no page errors", not errors, "; ".join(errors))
                browser.close()
        finally:
            stop(server)
            server_log.close()
    if FAILURES:
        print("FAILED: " + "; ".join(FAILURES))
        return 1
    print("Monitor sources checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
