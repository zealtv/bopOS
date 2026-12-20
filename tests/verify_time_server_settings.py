#!/usr/bin/env python3
"""Settings → Time server: serve time on and off, the port, a port that
can't be bound, and Smooth clock with its live gap to wall time.

Serving starts off and binds nothing. Turning it on answers NTP on the chosen
UDP port; the choice is saved in the host settings file beside the workspace
choice and survives a reload. A port another program holds shows why beside
the switch, and the dashboard keeps working. The journey never uses UDP 123:
it chooses a free port before turning serving on.
"""
from dashboard_process import launch_dashboard
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

sys.dont_write_bytecode = True
from project_fixture import data_root, project_path
from verify_manifest_param_visibility import FAILURES, ROOT, check, free_port, stop, wait_http


def ntp_answer(port, timeout=1.0):
    """The mode of the reply to one NTP client request, or None for no reply."""
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.settimeout(timeout)
    try:
        packet = bytearray(48)
        packet[0] = (4 << 3) | 3
        struct.pack_into("!I", packet, 40, int(time.time()) + 2208988800)
        client.sendto(packet, ("127.0.0.1", port))
        reply = client.recvfrom(1024)[0]
        return reply[0] & 0x7
    except (socket.timeout, ConnectionRefusedError):
        return None
    finally:
        client.close()


def write_fixture(temp):
    os.makedirs(os.path.join(temp, "assets"))
    os.makedirs(os.path.join(temp, "patches"))
    state = str(project_path(temp))
    with open(state, "w", encoding="utf-8") as target:
        json.dump({"schema": 1, "name": "Time server rig", "seats": {}}, target)
    return state


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-time-server-") as temp:
        state = write_fixture(temp)
        settings = os.path.join(temp, "bopos.host.json")
        http_port = free_port(socket.SOCK_STREAM)
        ntp_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        server_log = open(os.path.join(temp, "server.log"), "w", encoding="utf-8")
        server = launch_dashboard([
            sys.executable, os.path.join(ROOT, "dashboard", "server.py"),
            "--host", "127.0.0.1", "--port", str(http_port),
            "--listen-port", str(free_port(socket.SOCK_DGRAM)),
            "--stream-port", str(free_port(socket.SOCK_DGRAM)),
            "--send-port", str(free_port(socket.SOCK_DGRAM)),
            "--input-port", str(free_port(socket.SOCK_DGRAM)), "--osc-target", "127.0.0.1",
            "--data-dir", data_root(state), "--assets-dir", os.path.join(temp, "assets"),
            "--patches-dir", os.path.join(temp, "patches"), "--host-settings", settings,
            "--public-url", base_url, "--sim-no-engine",
        ], cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
        holder = None
        try:
            wait_http(base_url, server)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.set_default_timeout(10000)
                problems = []
                page.on("pageerror", lambda error: problems.append(str(error)))
                page.on("console", lambda message: problems.append(message.text)
                        if message.type == "error" else None)

                def saved():
                    try:
                        with open(settings, encoding="utf-8") as source:
                            return json.load(source).get("time_server")
                    except FileNotFoundError:
                        return None

                def status():
                    return page.locator("#time-status").inner_text().strip()

                page.goto(base_url + "/#settings")
                page.wait_for_selector("#tab-settings:not([hidden])")
                page.wait_for_function("() => installation.time_server !== undefined")

                # ---- off by default ----------------------------------------
                check("Time server is its own section after Event lead",
                      page.locator("#settings-time-title").inner_text().strip().lower() == "time server"
                      and page.evaluate("""() => document.getElementById('settings-event-panel')
                        .nextElementSibling.id === 'settings-time-panel'"""))
                check("Smooth clock starts on, at wall time: its gap reads in step",
                      page.locator("#time-smooth").is_checked()
                      and page.locator("#time-gap-note").inner_text().strip() == "in step with wall time",
                      page.locator("#time-gap").inner_text())
                # The page asks for the gap once a second while Settings shows.
                page.evaluate("""() => { window.statusReplies = 0;
                  ws.on('time_server_status', () => { window.statusReplies += 1; }); }""")
                page.wait_for_function("() => window.statusReplies >= 2", timeout=5000)
                check("the gap refreshes while Settings shows", True)
                shown = page.evaluate("""() => {
                  const out = [];
                  for (const gap of [-1_500_000_000, 2_345_678, -120_000, -42_000, 900]) {
                    ws.handlers.time_server_status.forEach((h) => h({...installation.time_server, gap_ns: gap}));
                    out.push(document.getElementById('time-gap').textContent + ' | '
                             + document.getElementById('time-gap-note').textContent);
                  }
                  return out; }""")
                check("the gap reads in s, ms or µs, behind or ahead",
                      shown == ["1.500 s | behind wall time, catching up",
                                "2.346 ms | ahead of wall time, easing back",
                                "120 µs | behind wall time, catching up",
                                "42 µs | in step with wall time",
                                "1 µs | in step with wall time"], repr(shown))
                page.click("#tab-button-osc")
                page.wait_for_selector("#tab-osc:not([hidden])")
                time.sleep(1.2)
                quiet_from = page.evaluate("() => window.statusReplies")
                time.sleep(2.2)
                check("no gap requests while another tab shows",
                      page.evaluate("() => window.statusReplies") == quiet_from)
                page.click("#tab-button-settings")
                page.wait_for_selector("#tab-settings:not([hidden])")
                check("serving starts off on port 123, with nothing saved",
                      not page.locator("#time-serve").is_checked()
                      and page.locator("#time-port").input_value() == "123"
                      and status() == "off" and saved() is None, status())

                # ---- choose a port, still off: nothing binds ---------------
                page.fill("#time-port", str(ntp_port))
                page.locator("#time-port").dispatch_event("change")
                page.wait_for_function(f"() => installation.time_server.port === {ntp_port}")
                check("a new port is saved with serving still off",
                      saved() == {"serve": False, "port": ntp_port, "smooth": True}, repr(saved()))
                check("with serving off nothing answers on the port", ntp_answer(ntp_port, .3) is None)

                # ---- on ----------------------------------------------------
                page.check("#time-serve")
                page.wait_for_function("() => installation.time_server.status === 'serving'")
                check("serving on says where", status() == f"serving on UDP {ntp_port}", status())
                check("an NTP client gets a server reply", ntp_answer(ntp_port) == 4)
                check("serving on is saved", saved() == {"serve": True, "port": ntp_port, "smooth": True}, repr(saved()))
                page.reload()
                page.wait_for_selector("#tab-settings:not([hidden])")
                page.wait_for_function("() => installation.time_server?.status === 'serving'")
                check("serving on survives a reload", page.locator("#time-serve").is_checked())

                # ---- a port another program holds --------------------------
                holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                holder.bind(("0.0.0.0", 0))
                held = holder.getsockname()[1]
                page.fill("#time-port", str(held))
                page.locator("#time-port").dispatch_event("change")
                page.wait_for_function("() => installation.time_server.status === 'error'")
                check("a held port says why beside the switch",
                      status().startswith(f"⚠ Could not listen on UDP port {held}")
                      and page.locator("#time-status").get_attribute("data-status") == "error", status())
                check("serving stays chosen and the old port is released",
                      page.locator("#time-serve").is_checked() and ntp_answer(ntp_port, .3) is None)
                check("the dashboard keeps serving its page",
                      page.evaluate("() => fetch('/').then((r) => r.ok)"))
                for width in (1440, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    check(f"the time server rows stay inside the page at {width}px",
                          page.evaluate("""() => ['time-serve', 'time-port', 'time-status', 'time-smooth', 'time-gap'].every((id) => {
                            const r = document.getElementById(id).getBoundingClientRect();
                            return r.left >= 0 && r.right <= innerWidth; })
                            && document.documentElement.scrollWidth <= innerWidth"""))
                page.set_viewport_size({"width": 1440, "height": 1000})

                # ---- off ---------------------------------------------------
                page.uncheck("#time-serve")
                page.wait_for_function("() => installation.time_server.status === 'off'")
                check("serving off is saved and says off",
                      saved() == {"serve": False, "port": held, "smooth": True} and status() == "off",
                      status())

                # ---- Smooth clock off and on -------------------------------
                page.uncheck("#time-smooth")
                page.wait_for_function("() => installation.time_server.smooth === false")
                check("Smooth clock off is saved and the gap reads as wall time",
                      saved()["smooth"] is False
                      and page.locator("#time-gap").inner_text().strip() == "—"
                      and "wall time" in page.locator("#time-gap-note").inner_text(),
                      page.locator("#time-gap-note").inner_text())
                page.reload()
                page.wait_for_selector("#tab-settings:not([hidden])")
                page.wait_for_function("() => installation.time_server?.smooth === false")
                check("Smooth clock off survives a reload", not page.locator("#time-smooth").is_checked())
                page.check("#time-smooth")
                page.wait_for_function("() => installation.time_server.smooth === true")
                check("Smooth clock back on starts again at wall time",
                      saved()["smooth"] is True
                      and page.locator("#time-gap-note").inner_text().strip() == "in step with wall time",
                      page.locator("#time-gap").inner_text())
                check("no page or console errors", not problems, "; ".join(problems))
                browser.close()
        finally:
            if holder is not None:
                holder.close()
            stop(server)
            server_log.close()
    if FAILURES:
        print("FAILED: " + "; ".join(FAILURES))
        return 1
    print("Time server settings checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
