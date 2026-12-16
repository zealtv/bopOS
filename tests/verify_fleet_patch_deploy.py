#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""Real dashboard + simfleet verification of whole-fleet patch deployment."""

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
UID_A = "02:53:49:4d:00:01"
UID_B = "02:53:49:4d:00:02"


def check(label, condition, detail=""):
    print("[{}] {}{}".format("PASS" if condition else "FAIL", label,
                             " -- " + detail if detail and not condition else ""),
          flush=True)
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


def write_patch(root, name, payload):
    path = os.path.join(root, name)
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "main.bin"), "wb") as target:
        target.write(payload)
    with open(os.path.join(path, "bopos.patch.json"), "w", encoding="utf-8") as target:
        json.dump({"engine": "test", "entrypoint": "main.bin", "params": [],
                   "caps": [], "slots": []}, target)


def add_existing(page, name):
    """Add Existing: list a catalog folder in the project (66-projects/6)."""
    page.click("#patch-add-existing")
    page.wait_for_selector("#patch-add-dialog[open]")
    page.select_option("#patch-add-select", name)
    page.click("#patch-add-confirm")
    page.wait_for_selector(f'#patch-list [data-patch="{name}"]')


def deploy_fleet(page, name):
    """Add the patch to the project, select it and Set Live it (Patches tab)."""
    if page.locator(f'#patch-list [data-patch="{name}"]').count() == 0:
        add_existing(page, name)
    page.click(f'#patch-list [data-patch="{name}"]')
    page.wait_for_function(
        "name => document.querySelector('#patch-detail h2')?.textContent.startsWith(name)",
        arg=name)
    page.click("#patch-deploy")


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-fleet-patch-") as temp:
        state_path = str(project_path(temp))
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
        os.makedirs(assets)
        os.makedirs(patches)
        write_patch(patches, "demo-pd", b"demo")
        write_patch(patches, "alpha", b"alpha-bytes")
        write_patch(patches, "beta", b"beta-bytes")
        # A new project: no Patch and no patches until Add Existing.
        state = {"schema": 1, "name": "Fleet patch deployment rig", "seats": {
            "1": {"id": 1, "name": "Finn", "positions": [[1, 1]],
                  "params": {}, "bound": UID_A},
            "2": {"id": 2, "name": "Ciro", "positions": [[2, 1]],
                  "params": {}, "bound": UID_B},
        }}
        with open(state_path, "w", encoding="utf-8") as target:
            json.dump(state, target)

        http_port = free_port(socket.SOCK_STREAM)
        listen_port = free_port(socket.SOCK_DGRAM)
        send_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        server_log_path = os.path.join(temp, "server.log")
        fleet_log_path = os.path.join(temp, "fleet.log")
        server_log = open(server_log_path, "w", encoding="utf-8")
        fleet_log = open(fleet_log_path, "w", encoding="utf-8")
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
                sys.executable, os.path.join(REPO, "tests", "simfleet_patch_list_loss.py"),
                "--devices", "2", "--target", "127.0.0.1", "--drop", "0",
                "--report-port", str(listen_port), "--cmd-port", str(send_port),
                "--hb-interval", "0.2", "--fetch-seconds", "0.3",
                "--patches-dir", patches,
                "--manifest", os.path.join(patches, "demo-pd", "bopos.patch.json"),
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1100})
                page_errors = []
                dialogs = []
                accept_dialog = True
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                def handle_dialog(dialog):
                    dialogs.append(dialog.message)
                    if accept_dialog:
                        dialog.accept()
                    else:
                        dialog.dismiss()
                page.on("dialog", handle_dialog)
                # These journeys inspect content using saved open-fold preferences.
                page.add_init_script("""for (const name of ['patch']) {
                    localStorage.setItem('bopos-fold:device.' + name, '1');
                }""")
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online")
                page.wait_for_function(
                    "uids => uids.every(uid => installation.devices?.[uid]?.online)",
                    arg=[UID_A, UID_B])
                page.wait_for_function(
                    "uid => Array.isArray(installation.devices?.[uid]?.patches)",
                    arg=UID_A)
                page.wait_for_function(
                    "uid => Array.isArray(installation.devices?.[uid]?.patches)",
                    arg=UID_B)

                page.click("#tab-button-patches")
                page.wait_for_selector(
                    "#tab-patches:not([hidden]) #patch-add-existing:not([disabled])")
                check("a new project lists no patches",
                      page.locator("#patch-list .patch-item").count() == 0)
                page.evaluate("ws.send('set_fleet_patch', {patch: 'alpha', confirmed: true})")
                time.sleep(.5)
                check("Set Live refuses a patch outside the project",
                      page.evaluate("() => installation.fleet_patch") is None)

                # Lose one post-fetch inventory reply; both boxes must still switch
                # promptly without selecting a device to trigger a manual query.
                started = time.monotonic()
                deploy_fleet(page, "alpha")
                page.wait_for_function(
                    "() => installation.fleet_patch?.name === 'alpha'"
                    " && document.querySelector('#fleet-patch-summary')?.innerText.includes('2 current')",
                    timeout=15000)
                elapsed = time.monotonic() - started
                check(f"lost post-fetch inventory recovers within twelve seconds ({elapsed:.3f}s)",
                      elapsed < 12)
                fleet_log.flush()
                with open(fleet_log_path, encoding="utf-8") as source:
                    log = source.read()
                    check("simfleet dropped exactly one post-fetch inventory reply",
                          log.count("TEST: dropped first post-fetch /os/patches reply") == 1)
                    check("host re-queried the lossy box before fleet convergence",
                          "TEST: received another patches query for lossy box" in log)
                check("whole-fleet deploy converges both assigned devices",
                      page.evaluate("uid => installation.devices[uid].patch_badge", arg=UID_A) == "current"
                      and page.evaluate("uid => installation.devices[uid].patch_badge", arg=UID_B) == "current")

                # A later deployment must move both devices together too.
                deploy_fleet(page, "beta")
                page.wait_for_function(
                    "() => installation.fleet_patch?.name === 'beta'"
                    " && document.querySelector('#fleet-patch-summary')?.innerText.includes('2 current')",
                    timeout=15000)
                check("a subsequent deployment switches both devices to beta",
                      page.evaluate("() => Object.values(installation.devices).every("
                                    "d => d.report?.patch === 'beta' && d.patch_badge === 'current')"))

                # Update is available even at rest. Cancel must send nothing;
                # accepting after a host edit converges only the selected box.
                page.click("#tab-button-devices")
                page.click(f'#device-roster [data-uid="{UID_A}"]')
                page.wait_for_function("() => !!document.querySelector('#fleet-patch-retry')?.onclick")
                check("current device offers Update patch", page.locator("#fleet-patch-retry").is_enabled()
                      and page.locator("#fleet-patch-retry").inner_text() == "Update patch")
                page.evaluate("""() => {
                    window.patchPushMessages = [];
                    const send = ws.send.bind(ws);
                    ws.send = (type, data) => { patchPushMessages.push({type, data}); send(type, data); };
                }""")
                accept_dialog = False
                page.click("#fleet-patch-retry")
                check("cancel sends no update", page.evaluate(
                    "() => !patchPushMessages.some(m => m.type === 'retry_fleet_patch')"))
                check("update confirmation explains engine restart", "restart" in dialogs[-1]
                      and "audio engine" in dialogs[-1])
                accept_dialog = True
                previous = page.evaluate("uid => installation.devices[uid].patches.find(p => p.name === 'beta').fingerprint", arg=UID_A)
                write_patch(patches, "beta", b"beta-edited-on-host")
                page.click("#fleet-patch-retry")
                page.wait_for_function("""previous => {
                    const d = installation.devices['02:53:49:4d:00:01'];
                    return d.patch_badge === 'current' && d.patches.some(p => p.name === 'beta' && p.fingerprint !== previous);
                }""", arg=previous, timeout=15000)
                check("Update patch sends the selected UID", page.evaluate(
                    "uid => patchPushMessages.some(m => m.type === 'retry_fleet_patch' && m.data.uid === uid)", arg=UID_A))
                check("single-device update leaves the other box's content alone", page.evaluate(
                    "uid => installation.devices[uid].patches.find(p => p.name === 'beta').fingerprint", arg=UID_B) == previous)

                # Render snapshot edge cases alongside the real fleet. These
                # synthetic arrivals cannot send OSC or disturb other journeys.
                page.evaluate("""() => {
                    installation.devices['offline-box'] = {uid: 'offline-box', online: false, alias: 'Offline Box'};
                    installation.devices['spare-box'] = {uid: 'spare-box', online: true, alias: 'Spare Box'};
                    installation.devices['sim-box'] = {uid: 'sim-box', online: true, virtual: true, seat_id: 3};
                    installation.seats['3'] = {id: 3, name: 'Simulated Seat', bound: 'sim-box'};
                    installation.seats['4'] = {id: 4, name: 'Offline Seat', bound: 'offline-box'};
                    render();
                }""")
                for uid, note in (("offline-box", "Offline — the patch can't be updated until this device is back."),
                                  ("spare-box", "Unbound — bind this device to a Seat before updating its patch.")):
                    page.click(f'#device-roster [data-uid="{uid}"]')
                    check(uid + " keeps a disabled action with an explanatory sentence",
                          page.locator("#fleet-patch-retry").is_disabled()
                          and page.locator("#patch-diagnostics .patch-target-note").inner_text().strip() == note,
                          page.locator("#patch-diagnostics .patch-target-note").inner_text())
                check("simulated diagnostic action is disabled with reason", page.evaluate("""() => {
                    const root = document.createElement('div');
                    root.innerHTML = patchDiagnostics(installation.devices['sim-box']);
                    return root.querySelector('#fleet-patch-retry').disabled
                        && root.querySelector('.patch-target-note').textContent
                           === 'Simulated device — only physical devices receive a patch update.';
                }"""))
                page.click(f'#device-roster [data-uid="{UID_A}"]')
                screenshot_dir = os.environ.get("BOPOS_PUSH_SCREENSHOTS")
                if screenshot_dir:
                    os.makedirs(screenshot_dir, exist_ok=True)
                    for width in (1440, 420):
                        page.set_viewport_size({"width": width, "height": 1100})
                        page.evaluate("document.querySelector('#patch-diagnostics').scrollIntoView({block: 'start'}); window.scrollBy(0, -55)")
                        page.screenshot(path=os.path.join(screenshot_dir, f"device-update-{width}.png"))
                page.click("#tab-button-patches")
                for uid, reason in (("offline-box", "offline"), ("spare-box", "unassigned"), ("sim-box", "simulated")):
                    check("push list explains " + reason, reason in page.locator(
                        f'#patch-push-list [data-push-uid="{uid}"]').inner_text().lower())
                check("no per-device picker can silently re-aim a push", page.locator("#fleet-patch-target").count() == 0)
                if screenshot_dir:
                    for width in (1440, 420):
                        page.set_viewport_size({"width": width, "height": 1100})
                        page.evaluate("document.querySelector('#patch-push-list').scrollIntoView({block: 'center'})")
                        page.screenshot(path=os.path.join(screenshot_dir, f"patch-push-list-{width}.png"))

                check("no page errors during the run", not page_errors, repr(page_errors))
                browser.close()
        finally:
            stop(fleet)
            stop(server)
            server_log.close()
            fleet_log.close()
        if FAILURES:
            with open(fleet_log_path, encoding="utf-8") as source:
                print("\nfleet log tail:\n", source.read()[-3000:])
            with open(server_log_path, encoding="utf-8") as source:
                print("\nserver log tail:\n", source.read()[-3000:])
    print()
    if FAILURES:
        print("FAILED:", ", ".join(FAILURES))
        return 1
    print("Whole-fleet patch deployment browser checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
