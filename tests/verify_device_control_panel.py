#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""Real-dashboard + simfleet verification for the Device-tab live-control panel
(thread 37, stitch 09).

Bob's rulings, each one a check:

  * device summary combines status and actions ahead of nine shared folds;
  * RSSI keeps its dBm reading and states good / marginal / poor health, while
    wired or unavailable remains neutral;
  * the panel is COLLAPSED by default and remembers the operator's choice;
  * an OFFLINE device shows its last known values, DISABLED -- never hidden;
  * one code path: a device write goes through the shared component and reaches
    only that device.

Device panels follow the shared fleet patch schema after deployment.

Owned by code surface (dashboard.js device detail + server live_* helpers).
"""

import json
import os
import random
import re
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
UID_C = "02:53:49:4d:00:03"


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


def wait_log(path, pattern, timeout=8):
    deadline = time.monotonic() + timeout
    rx = re.compile(pattern)
    while time.monotonic() < deadline:
        try:
            with open(path, encoding="utf-8") as source:
                if rx.search(source.read()):
                    return True
        except OSError:
            pass
        time.sleep(.1)
    return False


def write_patch(patches, name, params):
    path = os.path.join(patches, name)
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "main.bin"), "wb") as target:
        target.write(name.encode())
    with open(os.path.join(path, "bopos.patch.json"), "w",
              encoding="utf-8") as target:
        json.dump({"engine": "test", "entrypoint": "main.bin",
                   "params": params, "caps": [], "slots": []},
                  target)


# Successive fleet patches declare different params to expose schema changes.
ALPHA_PARAMS = [
    {"name": "density", "kind": "float", "min": 0, "max": 1, "default": .2,
     "dashboard": True},
]
BETA_PARAMS = [
    {"name": "shimmer", "kind": "float", "min": 0, "max": 1, "default": .4,
     "dashboard": True},
]

PANEL = "#device-control"
BODY = "#device-control-body"
TOGGLE = "#device-control-toggle"


def select_device(page, uid):
    page.click(f'#device-roster .device-row[data-uid="{uid}"]')
    page.wait_for_selector(PANEL)


def section_order(page):
    return page.evaluate(
        "() => [...document.querySelectorAll('#detail > section, #detail > details')]"
        ".map(s => s.id || s.querySelector('h2')?.textContent || '')")


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-device-control-") as temp:
        state_path = str(project_path(temp))
        assets = os.path.join(temp, "assets")
        patches = os.path.join(temp, "patches")
        os.makedirs(assets)
        os.makedirs(patches)
        write_patch(patches, "alpha", ALPHA_PARAMS)
        write_patch(patches, "beta", BETA_PARAMS)
        state = {
            "schema": 1, "name": "Device control rig",
            "fleet_patch": {"name": "alpha", "fingerprint": "a" * 64,
                            "staged_at": time.time()},
            "seats": {
                "1": {"id": 1, "name": "Finn", "positions": [[1, 1]],
                      "params": {"density": .2}, "bound": UID_A},
                "2": {"id": 2, "name": "Ciro", "positions": [[2, 1]],
                      "params": {"density": .2}, "bound": UID_B},
            },
            "device_registry": {
                UID_C: {"alias": "Imani Silver", "source": "custom",
                        "generator": 2, "device_enabled": True},
            },
        }
        with open(state_path, "w", encoding="utf-8") as target:
            json.dump(state, target)

        http_port = free_port(socket.SOCK_STREAM)
        listen_port = free_port(socket.SOCK_DGRAM)
        send_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        fleet_log_path = os.path.join(temp, "fleet.log")
        server_log = open(os.path.join(temp, "server.log"), "w",
                          encoding="utf-8")
        fleet_log = open(fleet_log_path, "w", encoding="utf-8")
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
                "--devices", "3", "--unassigned", "1",
                "--target", "127.0.0.1",
                "--report-port", str(listen_port),
                "--cmd-port", str(send_port),
                "--hb-interval", "0.3", "--boot-secs", "0.2",
                "--fetch-seconds", "0.3", "--patches-dir", patches,
                "--manifest", os.path.join(patches, "alpha",
                                           "bopos.patch.json"),
                "--assets-dir", assets,
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440,
                                                  "height": 1200})
                page.set_default_timeout(12000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("dialog", lambda dialog: dialog.accept())
                # These journeys inspect content using saved open-fold preferences.
                page.add_init_script("""for (const name of ['identity', 'assignment', 'patch', 'audio', 'logging', 'io', 'assets', 'report']) {
                    localStorage.setItem('bopos-fold:device.' + name, '1');
                }""")
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online")
                page.wait_for_function(
                    "uids => uids.every(uid => installation.devices?.[uid]?.online)",
                    arg=[UID_A, UID_B, UID_C])

                page.click("#tab-button-devices")
                page.wait_for_selector("#tab-devices:not([hidden])")
                # Seat rows carry data-uid too, so scope to the roster.
                select_device(page, UID_A)

                # Work against a browser-only device with neutral public-state
                # fields, while the real simfleet continues its heartbeat updates.
                # This makes fold transitions deterministic without changing a server.
                page.evaluate("""uid => {
                    window.detailOriginalSelected = selected;
                    const source = installation.devices[uid];
                    window.detailFixtureUid = '02:53:49:4d:ff:01';
                    installation.devices[detailFixtureUid] = {...source,
                        uid: detailFixtureUid, online:true, engine_alive:1,
                        patch_badge:'current', patch_switch:{}, wifi_sync:'in sync',
                        hostname_status:null, revoking_assignment:false,
                        audio_apply:null, log_apply:null, io_scan:null, io_error:null,
                        report:{hostname:'fixture', patch:'alpha', wifi:{managed:true},
                            io:{bus:null, scanned:false, modules:{}},
                            log:{destination:'internal', effective:'internal'}}};
                    selected = detailFixtureUid;
                    for (const key of ['identity','assignment','patch','control','audio','logging','io','assets','report'])
                        localStorage.removeItem('bopos-fold:device.' + key);
                    localStorage.removeItem('bopos.device-control-open');
                    renderDeviceDetail();
                }""", UID_A)
                check("a healthy device reads \"Healthy\"",
                      page.locator('#device-summary .device-health').inner_text().strip() == "Healthy")
                check("healthy device starts with all nine folds closed",
                      page.locator('#detail > details.fold[open]').count() == 0)
                identity = page.locator('[data-fold="device.identity"]')
                identity.locator(':scope > summary').click()
                page.wait_for_timeout(100)
                page.evaluate("renderDeviceDetail()")
                check("operator-opened fold survives device updates",
                      identity.get_attribute('open') is not None)
                check("focused fold header survives device updates",
                      identity.locator(':scope > summary').evaluate(
                          'e => document.activeElement === e'))
                alias_field = page.locator('#device-alias')
                alias_field.fill('Half typed')
                mark_value = alias_field.evaluate("e => {e.dataset.draftMark='kept'; return e.value;}")
                page.wait_for_timeout(1200)
                check("alias draft and focus survive simulated heartbeats",
                      alias_field.input_value() == mark_value
                      and alias_field.evaluate("e => e.dataset.draftMark === 'kept' && document.activeElement === e"))
                # A new fault opens another fold even while the alias guard
                # deliberately keeps the editable DOM alive.
                page.evaluate("""() => {
                    installation.devices[detailFixtureUid].patch_badge = 'failed';
                    renderDeviceDetail();
                }""")
                patch_fold = page.locator('[data-fold="device.patch"]')
                check("a new fault auto-opens its fold and shows the warning during typing",
                      patch_fold.get_attribute('open') is not None
                      and patch_fold.locator(':scope > summary .fold-warn').is_visible()
                      and alias_field.input_value() == mark_value)
                alias_field.evaluate('e => e.blur()')
                patch_fold.locator(':scope > summary').click()
                page.wait_for_timeout(100)
                page.evaluate('renderDeviceDetail()')
                check("operator may close a fault fold until the fault clears",
                      patch_fold.get_attribute('open') is None
                      and patch_fold.locator(':scope > summary .fold-warn').is_visible())
                page.evaluate("""() => {
                    installation.devices[detailFixtureUid].patch_badge = 'current'; renderDeviceDetail();
                    installation.devices[detailFixtureUid].patch_badge = 'failed'; renderDeviceDetail();
                }""")
                check("a recurring fault opens its fold again",
                      patch_fold.get_attribute('open') is not None)
                faults = page.evaluate("""() => {
                    const d = installation.devices[detailFixtureUid];
                    d.rev = {status:'err', phase:'provision', sha:'abc1234', model:'persistent', at:Date.now()/1000};
                    d.io_reinit = {sensor:{status:'err', error:'Simulated re-init failure'}};
                    renderDeviceDetail();
                    return ['identity','io'].every(key => {
                        const fold = document.querySelector(`[data-fold="device.${key}"]`);
                        return fold.open && !fold.querySelector('.fold-warn').hidden;
                    });
                }""")
                check("framework update and IO repair errors open their owning folds", faults)
                # Legacy preferences initialize the shared fold; later choices
                # use Fold's normal storage and keep the old body hook in sync.
                page.evaluate("""() => {
                    localStorage.setItem('bopos.device-control-open', '1');
                    renderDeviceDetail();
                }""")
                check("legacy stored Device control open state still applies",
                      page.locator('#device-control').get_attribute('open') is not None
                      and page.locator(BODY).get_attribute('hidden') is None)
                page.locator(TOGGLE).click()
                page.wait_for_timeout(100)
                page.evaluate('renderDeviceDetail()')
                check("new Device control choice overrides legacy preference",
                      page.locator('#device-control').get_attribute('open') is None)
                page.evaluate("""() => {
                    installation.devices[detailFixtureUid].engine_alive = 0; renderDeviceDetail();
                }""")
                # The Device control sentence only applies to a bound device; bind a
                # throwaway Seat for the reads and take it away again.
                bound_reading = """() => {
                    installation.seats['99'] = {id: 99, name: 'Wording seat', bound: detailFixtureUid};
                    renderDeviceDetail();
                    const out = {
                        health: document.querySelector('#device-summary .device-health').textContent.trim(),
                        why: document.querySelector('#device-control-body > p.dim').textContent};
                    delete installation.seats['99'];
                    renderDeviceDetail();
                    return out;
                }"""
                check("an online device with a stopped engine says so, in sentence case, and does not claim to be offline",
                      page.evaluate(bound_reading)
                      == {"health": "⚠ Engine stopped",
                          "why": "Audio engine stopped — showing the last known values."})
                check("stopped engine adds no Device control or Audio warning",
                      page.locator('#device-control').get_attribute('open') is None
                      and page.locator('#device-control').get_attribute('data-fold-problem') is None
                      and page.locator('[data-fold="device.audio"]').get_attribute('data-fold-problem') is None)
                page.evaluate("""() => {installation.devices[detailFixtureUid].online = false; renderDeviceDetail();}""")
                check("an offline device keeps the last-known-values sentence and a sentence-case health",
                      page.evaluate(bound_reading)
                      == {"health": "⚠ Offline", "why": "Offline — showing the last known values."})
                check("offline adds no Device control or Audio warning",
                      page.locator('#device-control').get_attribute('open') is None
                      and page.locator('[data-fold="device.audio"]').get_attribute('open') is None)
                own_fault = page.evaluate("""() => {
                    const d = installation.devices[detailFixtureUid];
                    d.report.audio = {configured:{card:'card', sample_rate:48000, period_size:256, nperiods:2},
                        active:{card:'card', sample_rate:44100, period_size:512, nperiods:2}, cards:[{id:'card'}], status:'active'};
                    renderDeviceDetail();
                    const fold = document.querySelector('[data-fold="device.audio"]');
                    return fold.open && fold.querySelector('.fold-fault').textContent === 'Saved settings not active'
                        && fold.querySelector('.device-fault-row').textContent.includes('⚠ Saved settings not active');
                }""")
                check("Audio's own mismatch names its fault and marks its offending row", own_fault)
                patch_notice = page.evaluate("""() => {
                    const line = document.querySelector('#device-summary .device-patch-sentence');
                    return line.classList.contains('device-patch-warning') && line.textContent.startsWith('⚠ ')
                        && document.querySelector('#patch-diagnostics .device-fault-row').textContent.startsWith('⚠ ');
                }""")
                check("confirmed patch fault warns in summary and diagnostics", patch_notice)
                fields = identity.locator('dt').all_text_contents()
                check("Identity omits facts already in the summary", not set(fields) & {'Seat','Health','Last seen','RSSI'})
                page.set_viewport_size({"width": 390, "height": 844})
                beside = page.evaluate("""() => {
                    const name = document.querySelector('#device-summary h2').getBoundingClientRect();
                    const enable = document.querySelector('#device-summary .device-enabled-control').getBoundingClientRect();
                    return name.right <= enable.left && name.top < enable.bottom && name.bottom > enable.top
                        && document.documentElement.scrollWidth <= innerWidth;
                }""")
                check("phone Enable/Disable remains beside the device name without overflow", beside)
                check("Enable/Disable matches the action button height",
                      page.evaluate("() => document.querySelector('#device-enabled-toggle').getBoundingClientRect().height === document.querySelector('#device-summary [data-identify]').getBoundingClientRect().height"))
                page.set_viewport_size({"width": 1440, "height": 1200})
                check("summary retains primary Identify and separate danger actions",
                      page.locator('#device-summary [data-identify].btn-primary').count() == 1
                      and page.locator('#device-summary .device-danger-actions .btn-danger').count() == 2
                      and page.locator('#device-summary [data-action="reboot"].btn-primary').count() == 0)
                page.evaluate("""() => {
                    delete installation.devices[detailFixtureUid];
                    selected = detailOriginalSelected;
                    for (const key of ['identity','assignment','patch','audio','logging','io','assets','report'])
                        localStorage.setItem('bopos-fold:device.' + key, '1');
                    localStorage.removeItem('bopos-fold:device.control');
                    localStorage.removeItem('bopos.device-control-open');
                    renderDeviceDetail();
                }""")

                # --- status hierarchy: status -> actions -> the rest ---
                order = section_order(page)
                ids = [item.strip().lower() for item in order]
                check("Device summary leads the nine detail folds",
                      ids == ["device-summary", "", "device-binding", "patch-diagnostics", "device-control", "device-audio", "device-log", "device-io", "", ""], repr(order))
                # Standalone actions share one height: the row height on a wide
                # window, 32px (never less than the row height) on a phone. Form
                # buttons keep the height of the field beside them.
                standalone = ("#device-summary .device-summary-actions button, "
                              "#device-summary .device-enabled-control button, "
                              "#device-open-seat, #device-open-assets, #refresh-report, "
                              "#fleet-patch-retry, #detail [data-wifi-adopt]")
                # Scan and Re-init belong to the I/O card, which keeps its own 36px on a
                # wide window and joins the 32px phone height.
                io_buttons = "#detail .device-io button"
                def standalone_heights(sel=None):
                    return page.evaluate("""sel => [...document.querySelectorAll(sel)].filter(b => b.offsetParent)
                        .map(b => [b.id || b.dataset.action || b.textContent.trim(), Math.round(b.getBoundingClientRect().height)])""",
                        sel or standalone)
                wide = standalone_heights()
                check("standalone detail buttons share one height on a wide window",
                      len(wide) >= 6 and {h for _, h in wide} == {24}, repr(wide))
                io_wide = standalone_heights(io_buttons)
                check("Scan and Re-init stay 36px on a wide window",
                      len(io_wide) >= 1 and {h for _, h in io_wide} == {36}, repr(io_wide))
                page.set_viewport_size({"width": 390, "height": 844})
                phone = standalone_heights()
                check("standalone detail buttons are 32px tall on a phone, all alike",
                      len(phone) >= 6 and {h for _, h in phone} == {32}, repr(phone))
                io_phone = standalone_heights(io_buttons)
                check("Scan and Re-init are 32px tall on a phone, like the other actions",
                      len(io_phone) >= 1 and {h for _, h in io_phone} == {32}, repr(io_phone))
                page.set_viewport_size({"width": 1440, "height": 1200})
                action_controls = page.locator(
                    "#device-summary [data-action], #device-summary [data-identify]")
                check("moved Device Actions retain their bindings",
                      action_controls.count() == 5
                      and action_controls.evaluate_all(
                          "nodes => nodes.every(node => "
                          "typeof node.onclick === 'function')"))

                # Thresholds are part of the UI meaning, not incidental color.
                def rssi(value):
                    return page.evaluate(
                        """([uid, value]) => {
                          installation.devices[uid].rssi = value;
                          renderDeviceDetail();
                          const mark = document.querySelector('.device-rssi');
                          return {health: mark?.dataset.rssiHealth,
                                  text: mark?.textContent};
                        }""", [UID_A, value])

                check("RSSI -60 dBm is good",
                      rssi(-60) == {"health": "good",
                                    "text": "-60 dBm · good"})
                check("RSSI -61 through -75 dBm is marginal",
                      rssi(-61)["health"] == "marginal"
                      and rssi(-75)["health"] == "marginal")
                check("RSSI below -75 dBm is poor",
                      rssi(-76) == {"health": "poor",
                                    "text": "⚠ -76 dBm · poor"})
                check("wired or unavailable RSSI stays neutral",
                      rssi(None) == {"health": "neutral",
                                     "text": "wired / unavailable"})
                theme_colors = {}
                for theme in ("light", "dark"):
                    theme_colors[theme] = page.evaluate(
                        """([uid, theme]) => {
                          document.documentElement.dataset.theme = theme;
                          const color = value => {
                            installation.devices[uid].rssi = value;
                            renderDeviceDetail();
                            const mark = document.querySelector('.device-rssi');
                            return {text:getComputedStyle(mark).color, dot:getComputedStyle(mark,'::before').backgroundColor};
                          };
                          return [color(-60), color(-70), color(-76),
                                  color(null)];
                        }""", [UID_A, theme])
                check("ordinary RSSI uses neutral text while dots carry quality in both themes",
                      all(colors[0]['text'] == colors[1]['text'] == colors[3]['text']
                          and colors[2]['text'] != colors[0]['text']
                          and len({color['dot'] for color in colors[:3]}) == 3
                          for colors in theme_colors.values()),
                      repr(theme_colors))
                page.evaluate(
                    "() => { delete document.documentElement.dataset.theme; }")

                # --- collapsed by default, and remembered ---
                check("device control is collapsed by default",
                      page.locator(BODY).get_attribute("hidden") is not None)
                page.click(TOGGLE)
                page.wait_for_selector(BODY + ":not([hidden])")
                check("the toggle opens the panel",
                      page.locator(BODY + " .live-param").count() >= 1)
                page.reload()
                page.wait_for_selector("#ws-status.online")
                page.click("#tab-button-devices")
                select_device(page, UID_A)
                check("the open choice is remembered across a reload",
                      page.locator(BODY).get_attribute("hidden") is None)

                # --- fresh unbound device: full detail, safe default values ---
                # Recreate Imani's first-session record at the moment of the
                # click. The snapshot is taken synchronously with rendering so
                # the simulator's report replies cannot race the null-state
                # assertions.
                unbound = page.evaluate(
                    """uid => {
                      const device = installation.devices[uid];
                      Object.assign(device, {
                        id: -1, report: null, patches: null, assets: null,
                        declared: null,
                      });
                      document.querySelector(
                        `#device-roster .device-row[data-uid="${uid}"]`
                      ).click();
                      const detail = document.querySelector("#detail");
                      const controls = [...detail.querySelectorAll(
                        "#device-control [data-live-param]")];
                      const density = detail.querySelector(
                        '#device-control input[type="range"]'
                        + '[data-param-path="density"]');
                      return {
                        selected: document.querySelector(
                          `#device-roster .device-row[data-uid="${uid}"]`
                        ).classList.contains("selected"),
                        text: detail.innerText,
                        controls: controls.length,
                        allDisabled: controls.every(node => node.disabled),
                        densityValue: density?.value,
                        densityReadout: density?.closest(".live-param")
                          ?.querySelector("output")?.textContent,
                        assignment: !!detail.querySelector("#device-binding"),
                        diagnostics: !!detail.querySelector(
                          "#patch-diagnostics"),
                        actions: detail.querySelectorAll(
                          "[data-action], [data-identify]").length,
                        enabled: !!detail.querySelector(
                          "#device-enabled-toggle"),
                        audio: !!detail.querySelector("#device-audio"),
                        logging: !!detail.querySelector("#device-log"),
                        assets: !!detail.querySelector(
                          ".device-assets-summary"),
                        report: !!detail.querySelector("#refresh-report"),
                      };
                    }""", UID_C)
                check("fresh unbound roster selection opens Imani detail",
                      unbound["selected"]
                      and "Imani Silver" in unbound["text"]
                      and UID_C in unbound["text"]
                      and "unbound" in unbound["text"].lower(),
                      repr(unbound))
                check("fresh unbound detail exposes administration surfaces",
                      unbound["assignment"] and unbound["diagnostics"]
                      and unbound["actions"] == 5 and unbound["enabled"]
                      and unbound["audio"] and unbound["logging"]
                      and unbound["assets"] and unbound["report"],
                      repr(unbound))
                check("unbound controls show patch defaults and provenance",
                      unbound["controls"] >= 1 and unbound["allDisabled"]
                      and unbound["densityValue"] == "0.2"
                      and unbound["densityReadout"] == "0.2"
                      and "showing patch defaults" in unbound["text"].lower(),
                      repr(unbound))

                page.evaluate(
                    """() => {
                      window.__unboundControlMessages = [];
                      const original = ws.send.bind(ws);
                      ws.send = (kind, data) => {
                        if (kind === "set_live_param"
                            || kind === "set_live_automation") {
                          window.__unboundControlMessages.push({kind, data});
                        }
                        return original(kind, data);
                      };
                      document.querySelector(
                        '#device-control input[data-live-param]'
                      )?.click();
                      document.querySelector(
                        '#device-control [data-gen-toggle]'
                      )?.click();
                    }""")
                check("unbound disabled controls emit no content messages",
                      page.evaluate(
                          "() => window.__unboundControlMessages.length") == 0)

                # --- one code path: a device write reaches only that device ---
                select_device(page, UID_A)
                slider = (BODY + ' input[type="range"][data-live-param]'
                          '[data-param-path="density"]')
                check("the panel renders the shared component's rows",
                      page.locator(slider).count() == 1
                      and page.get_attribute(slider, "data-live-scope")
                      == "device")
                page.eval_on_selector(
                    slider,
                    "node => { node.value = '0.63';"
                    " node.dispatchEvent(new Event('change', "
                    "{bubbles: true})); }")
                check("a device-scoped write reaches the wire",
                      wait_log(fleet_log_path, r"p/density=0\.63"),
                      "fleet log missing the device write")
                only_one = page.wait_for_function(
                    "() => installation.seats['1'].params.density === 0.63"
                    " && installation.seats['2'].params.density !== 0.63",
                    timeout=8000)
                check("the write lands on that device's seat only",
                      only_one is not None)

                # --- device controls follow a fleet patch change ---
                page.click("#tab-button-patches")
                page.wait_for_selector(
                    "#tab-patches:not([hidden]) #patch-add-existing:not([disabled])")
                page.click("#patch-add-existing")
                page.wait_for_selector("#patch-add-dialog[open]")
                page.select_option("#patch-add-select", "beta")
                page.click("#patch-add-confirm")
                page.wait_for_selector('#patch-list [data-patch="beta"]')
                page.click('#patch-list [data-patch="beta"]')
                page.wait_for_function(
                    "() => document.querySelector('#patch-deploy')?.innerText === 'Set Live'")
                page.click("#patch-deploy")
                page.wait_for_function(
                    "() => installation.fleet_patch?.name === 'beta'"
                    " && installation.live_controls?.patch === 'beta'",
                    timeout=20000)

                page.click("#tab-button-devices")
                select_device(page, UID_B)
                check("a device renders the fleet patch's params",
                      page.locator(
                          BODY + ' [data-live-param]'
                          '[data-param-path="shimmer"]').count() >= 1
                      and page.locator(
                          BODY + ' [data-live-param]'
                          '[data-param-path="density"]').count() == 0)
                check("the panel names the patch it is showing",
                      "beta" in page.locator(PANEL).inner_text().lower()
                      and "fleet patch" in page.locator(PANEL).inner_text().lower())

                # --- offline: last values, disabled, never hidden ---
                stop_process(fleet)
                fleet = None
                # The offline sweep marks a device down 30 s after its last
                # heartbeat, so this wait has to outlast that.
                page.wait_for_function(
                    "uid => installation.devices[uid]?.online === false",
                    arg=UID_B, timeout=45000)
                select_device(page, UID_B)
                check("an offline device still shows its control panel",
                      page.locator(PANEL).count() == 1
                      and page.locator(BODY).get_attribute("hidden") is None)
                check("offline controls are disabled, not hidden",
                      page.locator(BODY + " [data-live-param]").count() >= 1
                      and page.eval_on_selector_all(
                          BODY + " [data-live-param]",
                          "nodes => nodes.every(n => n.disabled)"))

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
    print("Device control panel checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
