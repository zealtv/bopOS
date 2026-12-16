#!/usr/bin/env python3
"""Patches tab device status after a push, one target online and one offline.

bug-9-push-device-status: Bob's report was that the device formatting breaks
after pushing a patch. The patch list row's summary ran past the left panel,
and the summary read "1 unknown / last seen" while the Push targets said
"offline". This journey pushes with a real dashboard and simfleet, lets one
device go offline, then checks the list row stays inside its panel and that the
summary and the target rows say the same thing.
"""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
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
UID_ONLINE = "02:53:49:4d:00:01"
UID_OFFLINE = "02:53:49:4d:00:02"


def check(label, condition, detail=""):
    print("[{}] {}{}".format("PASS" if condition else "FAIL", label,
                             " -- " + detail if detail and not condition else ""),
          flush=True)
    if not condition:
        FAILURES.append(label)


def free_port(kind):
    probe = socket.socket(socket.AF_INET, kind)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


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


def write_patch(root, name, payload):
    path = os.path.join(root, name)
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "main.bin"), "wb") as target:
        target.write(payload)
    with open(os.path.join(path, "bopos.patch.json"), "w", encoding="utf-8") as target:
        json.dump({"engine": "test", "entrypoint": "main.bin", "params": [],
                   "caps": [], "slots": []}, target)


GEOMETRY = """() => {
  const side = document.querySelector('.patch-sidebar').getBoundingClientRect();
  const item = document.querySelector('#patch-list .patch-item');
  const box = item.getBoundingClientRect();
  const tag = item.querySelector('.patch-live-tag')?.getBoundingClientRect();
  const note = item.querySelector('small');
  return {sideRight: side.right, itemRight: box.right, tagRight: tag ? tag.right : null,
          noteText: note.innerText, noteClient: note.clientWidth, noteScroll: note.scrollWidth,
          noteRight: note.getBoundingClientRect().right};
}"""

STATUS = """() => ({
  summary: document.querySelector('#fleet-patch-summary')?.innerText || '',
  note: document.querySelector('#patch-list .patch-item small')?.innerText || '',
  rows: [...document.querySelectorAll('#patch-push-list li')].map(li => ({
    uid: li.dataset.pushUid, text: li.querySelector('.dim').innerText.trim()})),
})"""


def count_in(summary, word):
    found = re.search(r"(\d+) " + re.escape(word), summary)
    return int(found.group(1)) if found else 0


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-patch-push-status-") as temp:
        state_path = str(project_path(temp))
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
        os.makedirs(assets)
        os.makedirs(patches)
        write_patch(patches, "demo-pd", b"demo")
        write_patch(patches, "status-patch", b"push-status-bytes")
        state = {"schema": 1, "name": "Push status rig", "patches": ["status-patch"], "seats": {
            "1": {"id": 1, "name": "Pema", "positions": [[1, 1]], "params": {}, "bound": UID_OFFLINE},
            "2": {"id": 2, "name": "Zara", "positions": [[2, 1]], "params": {}, "bound": UID_ONLINE},
        }}
        with open(state_path, "w", encoding="utf-8") as target:
            json.dump(state, target)

        http_port = free_port(socket.SOCK_STREAM)
        listen_port = free_port(socket.SOCK_DGRAM)
        send_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        log = open(os.path.join(temp, "rig.log"), "w", encoding="utf-8")
        server = fleet = None

        def start_fleet(count):
            return subprocess.Popen([
                sys.executable, os.path.join(REPO, "tools", "simfleet.py"),
                "--devices", str(count), "--target", "127.0.0.1",
                "--report-port", str(listen_port), "--cmd-port", str(send_port),
                "--hb-interval", "0.2", "--fetch-seconds", "0.3",
                "--patches-dir", patches,
                "--manifest", os.path.join(patches, "demo-pd", "bopos.patch.json"),
            ], cwd=REPO, stdout=log, stderr=subprocess.STDOUT)

        try:
            server = launch_dashboard([
                sys.executable, os.path.join(REPO, "dashboard", "server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(listen_port), "--send-port", str(send_port),
                "--osc-target", "127.0.0.1", "--data-dir", data_root(state_path),
                "--assets-dir", assets, "--patches-dir", patches,
                "--public-url", base_url,
            ], cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            fleet = start_fleet(2)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.set_default_timeout(15000)
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on("dialog", lambda dialog: dialog.accept())
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online", state="attached")
                page.wait_for_function(
                    "uids => uids.every(uid => installation.devices?.[uid]?.online)",
                    arg=[UID_ONLINE, UID_OFFLINE])
                # Both nodes have been seen; now only one comes back, so the
                # other goes offline when the dashboard's 30 s sweep catches up.
                stop(fleet)
                fleet = start_fleet(1)
                page.wait_for_function(
                    "uid => installation.devices[uid]?.online === false",
                    arg=UID_OFFLINE, timeout=60000)
                page.wait_for_function(
                    "uid => Array.isArray(installation.devices[uid]?.patches)",
                    arg=UID_ONLINE, timeout=30000)

                page.click("#tab-button-patches")
                page.click('#patch-list [data-patch="status-patch"]')
                page.click("#patch-deploy")
                page.wait_for_function(
                    "uid => installation.fleet_patch?.name === 'status-patch'"
                    " && installation.devices[uid].patch_badge === 'current'",
                    arg=UID_ONLINE, timeout=20000)
                page.wait_for_function("() => document.querySelector('#fleet-patch-summary')")

                for width in (1440, 900, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    time.sleep(.2)
                    geometry = page.evaluate(GEOMETRY)
                    check(f"{width}px: the list row stays inside the Patches panel",
                          geometry["itemRight"] <= geometry["sideRight"] + .5, repr(geometry))
                    check(f"{width}px: the Live tag stays inside the Patches panel",
                          geometry["tagRight"] is None or geometry["tagRight"] <= geometry["sideRight"] + .5,
                          repr(geometry))
                    check(f"{width}px: the row's summary is truncated, not overflowing",
                          geometry["noteRight"] <= geometry["sideRight"] + .5, repr(geometry))
                page.set_viewport_size({"width": 1440, "height": 900})

                status = page.evaluate(STATUS)
                summary = status["summary"]
                offline_rows = [row for row in status["rows"] if row["text"] == "offline"]
                reaching = [row for row in status["rows"] if row["text"] == "Will receive patch"]
                check("the list row and the detail card carry the same summary",
                      status["note"] == summary and summary != "", repr(status))
                check("the summary names the offline device as offline, as the Push targets do",
                      count_in(summary, "offline") == len(offline_rows) == 1, repr(status))
                check("the summary names the reachable current device as current",
                      count_in(summary, "current") == len(reaching) == 1, repr(status))
                check("the summary has no dangling 'last seen' label",
                      "last seen" not in summary.lower(), repr(status))
                check("the summary counts every assigned target once",
                      summary.startswith("2 assigned targets")
                      and count_in(summary, "offline") + count_in(summary, "current") == 2, repr(status))

                # A switch that failed on the reachable device, drawn from the
                # same broadcast shape. The server derives the badge; this
                # fixes a failed one in place to check the wording it reaches.
                page.evaluate("""uid => {
                    installation.devices[uid].patch_badge = 'failed';
                    render();
                }""", UID_ONLINE)
                status = page.evaluate(STATUS)
                summary = status["summary"]
                check("a failed switch reads 'switch failed' beside the offline target",
                      count_in(summary, "switch failed") == 1 and count_in(summary, "offline") == 1,
                      repr(status))
                check("the failed target still lists as receiving the patch",
                      [row["text"] for row in status["rows"] if row["uid"] == UID_ONLINE]
                      == ["Will receive patch"], repr(status))
                check("the failed summary still has no dangling 'last seen' label",
                      "last seen" not in summary.lower(), repr(status))
                check("no page errors", not page_errors, repr(page_errors))
                browser.close()
        finally:
            stop(fleet)
            stop(server)
            log.close()
    if FAILURES:
        print("\nFAILED: " + "; ".join(FAILURES), flush=True)
        return 1
    print("Patch push status browser checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
