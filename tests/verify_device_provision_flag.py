#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""Real-dashboard + simfleet journey for the provision-level flag (contract 1.27).

A node reports `provision: {installed, required}` in /os/report. One node runs
newer bopOS against older root-installed pieces (1 of 2, as after a hand
`git pull`), one is up to date (2 of 2), and one older node sends no levels.
Only the first is flagged "needs bopos update": in the roster, its tooltip,
the device detail's version fact and identity fold, and the raw report lists
both levels. Set BOPOS_CAPTURE_DIR to save captures of the flagged device.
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
HERE = os.path.realpath(os.path.dirname(__file__))
REPO = HERE
while not os.path.isfile(os.path.join(REPO, "tools", "simfleet.py")):
    parent = os.path.dirname(REPO)
    if parent == REPO:
        raise SystemExit("cannot locate bopOS repository")
    REPO = parent

FAILURES = []
RESERVED = set()
HASH = "a1b2c3d"
CASES = [  # uid, simfleet --provision value, flagged
    ("02:53:49:4d:00:01", "1/2", True),
    ("02:53:49:4d:00:02", "2/2", False),
    ("02:53:49:4d:00:03", "-", False),
]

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



def main():
    with tempfile.TemporaryDirectory(prefix="bopos-provision-flag-") as temp:
        state_path = str(project_path(temp))
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
        os.makedirs(assets)
        os.makedirs(os.path.join(patches, "alpha"))
        with open(os.path.join(patches, "alpha", "main.bin"), "wb") as target:
            target.write(b"alpha")
        with open(os.path.join(patches, "alpha", "bopos.patch.json"), "w",
                  encoding="utf-8") as target:
            json.dump({"engine": "test", "entrypoint": "main.bin",
                       "params": [], "caps": [], "slots": []}, target)
        with open(state_path, "w", encoding="utf-8") as target:
            json.dump({"schema": 1, "name": "Provision flag rig", "seats": {}}, target)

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
                "--devices", "3", "--target", "127.0.0.1",
                "--report-port", str(listen_port), "--cmd-port", str(send_port),
                "--hb-interval", "0.3", "--boot-secs", "0.2",
                "--patches-dir", patches,
                "--manifest", os.path.join(patches, "alpha", "bopos.patch.json"),
                "--assets-dir", assets, "--version", HASH,
                "--release", "1.1.0",
                "--provision", ",".join(case[1] for case in CASES),
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1200})
                page.set_default_timeout(12000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.add_init_script("""for (const name of ['identity', 'patch', 'report']) {
                    localStorage.setItem('bopos-fold:device.' + name, '1');
                }""")
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online")
                page.wait_for_function(
                    "uids => uids.every(uid => installation.devices?.[uid]?.online)",
                    arg=[case[0] for case in CASES])
                page.click("#tab-button-devices")
                page.wait_for_selector("#tab-devices:not([hidden])")
                for uid, flag, flagged in CASES:
                    page.wait_for_function(
                        "uid => installation.devices[uid]?.report?.git_rev", arg=uid)
                    raw = page.evaluate(
                        "uid => installation.devices[uid].report.provision ?? null", arg=uid)
                    want = None if flag == "-" else dict(
                        zip(("installed", "required"), map(int, flag.split("/"))))
                    check(f"{uid[-2:]} dashboard keeps provision on the device report",
                          raw == want, repr(raw))
                    row = page.locator(f'#device-roster .device-row[data-uid="{uid}"]')
                    tip = row.get_attribute("data-tip") or ""
                    check(f"{uid[-2:]} roster row {'shows' if flagged else 'does not show'} the flag",
                          ("needs bopos update" in row.inner_text()) == flagged,
                          row.inner_text())
                    check(f"{uid[-2:]} roster tooltip {'explains' if flagged else 'does not mention'} the flag",
                          ("Needs bopos update: run it on this device." in tip) == flagged, tip)
                    if flagged:
                        check(f"{uid[-2:]} tooltip names both levels",
                              "Its setup is at level 1; its bopOS needs level 2." in tip, tip)
                    page.click(f'#device-roster .device-row[data-uid="{uid}"]')
                    page.wait_for_function(
                        "uid => document.querySelector('#detail')?.innerText.includes(uid)",
                        arg=uid)
                    version = page.locator('#detail [data-device-fact="version"]')
                    check(f"{uid[-2:]} version fact {'is' if flagged else 'is not'} marked",
                          ("Needs bopos update" in version.inner_text()) == flagged,
                          version.inner_text())
                    identity = page.locator("#detail").inner_text()
                    check(f"{uid[-2:]} identity fold {'carries' if flagged else 'does not carry'} the fault",
                          ("Needs bopos update" in identity) == flagged, identity[:400])
                    facts = page.locator("#detail dl").last.inner_text()
                    if want is not None:
                        check(f"{uid[-2:]} raw report lists both levels",
                              f"{want['installed']} installed · {want['required']} required"
                              in facts, facts)
                    capture = os.environ.get("BOPOS_CAPTURE_DIR")
                    if capture and flagged:
                        page.screenshot(path=os.path.join(capture, "provision-flag-detail.png"),
                                        full_page=False)
                        row.hover()
                        page.wait_for_timeout(600)
                        page.screenshot(path=os.path.join(capture, "provision-flag-roster.png"),
                                        full_page=False)
                check("no page errors", not errors, repr(errors))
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
    print("Device provision flag checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
