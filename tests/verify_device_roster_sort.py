"""Real dashboard + four physical-protocol peers: the Devices roster order.

The roster used to sort by last heartbeat, so rows swapped places every few
seconds. It now holds a chosen order (name, seat, status, signal, IP, patch
problems) with name and uid as tie-breaks, and remembers the choice.
"""
from dashboard_process import launch_dashboard
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from verify_log_destination import (PhysicalPeer, free_port, physical_host,
                                    wait_http, stop, write_fixture, ROOT)
from project_fixture import data_root, project_path

# uid -> (alias, seat id or -1, rssi or None); listed in no meaningful order.
PEERS = {
    "02:53:49:4d:00:11": ("Cara Moss", -1, -55),
    "02:53:49:4d:00:12": ("Abel Fern", 1, -70),
    "02:53:49:4d:00:13": ("Dora Vale", 0, None),
    "02:53:49:4d:00:14": ("Bea Lark", -1, -40),
}
UIDS = list(PEERS)


class RosterPeers(PhysicalPeer):
    beat = 0
    quiet = False

    def heartbeat(self):
        if self.quiet:
            return
        # Rotate the send order so a heartbeat-driven sort would reshuffle.
        self.beat += 1
        shift = self.beat % len(UIDS)
        for uid in UIDS[shift:] + UIDS[:shift]:
            alias, seat, rssi = PEERS[uid]
            args = [uid, seat, "physical-test", 1] + ([rssi] if rssi is not None else [])
            self.send("/hb", *args)


def write_roster_fixture(root):
    patches, assets, state, manifest = write_fixture(root)
    data = json.loads(Path(state).read_text(encoding="utf-8"))
    data["seats"] = {
        str(seat): {"id": seat, "name": f"Seat {seat}", "bound": uid,
                    "positions": [], "params": {}}
        for uid, (_alias, seat, _rssi) in PEERS.items() if seat >= 0}
    data["device_registry"] = {
        uid: {"alias": alias, "source": "custom", "generator": 2, "device_enabled": True}
        for uid, (alias, _seat, _rssi) in PEERS.items()}
    Path(state).write_text(json.dumps(data), encoding="utf-8")
    return patches, assets, state, manifest


def roster(page):
    return page.evaluate(
        "() => [...document.querySelectorAll('#device-roster .device-row')]"
        ".map(row => row.querySelector('strong').textContent)")


def capture_exception_roster(page, destination):
    """Optional review evidence from explicit browser state, not simulated telemetry.

    BOPOS_ROSTER_SCREENSHOTS=<dir> saves both themes at 1440x900 and
    390x1000. The taller phone viewport lets every pill be judged at once;
    shots.py retains the ordinary 390x844 fleet captures separately.
    """
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    page.evaluate("""() => {
      window.reviewRosterSaved = {installation, selected, selectedSeat, deviceSort, deviceFilter};
      const cases = [
        ['Abel Fern', {online:false}],
        ['Bea Lark', {engine_alive:0}],
        ['Cara Moss', {patch_badge:'failed', patch_switch:{reason:'Fixture switch failure'}}],
        ['Dora Vale', {device_enabled:false}],
        ['Elif Lemon', {wifi_sync:'differs'}],
        ['Finn Jet', {report:{release:'0.9.0', wifi:{managed:true}}}],
        ['Gale Reed', {}]
      ];
      const devices = Object.fromEntries(cases.map(([alias, facts], i) => {
        const uid = `02:53:49:4d:01:0${i}`;
        return [uid, {uid, alias, online:true, engine_alive:1, device_enabled:true,
          patch_badge:'current', wifi_sync:'in sync', rssi:-55, last_seen:Date.now()/1000,
          report:{release:'1.0.0', wifi:{managed:true}}, ...facts}];
      }));
      installation = {...installation, devices, seats:{}};
      selected = null; selectedSeat = null; deviceSort = 'name'; deviceFilter = 'all';
      render();
    }""")
    try:
        for theme in ("light", "dark"):
            page.locator('#theme-select').evaluate(
                "(el, theme) => { el.value=theme; el.dispatchEvent(new Event('change')); }", theme)
            for width, height in ((1440, 900), (390, 1000)):
                page.set_viewport_size({"width": width, "height": height})
                page.evaluate("render(); window.scrollTo(0,0)")
                pills = page.locator('#device-roster .device-exception')
                assert pills.evaluate_all("els => els.map(e => e.dataset.problem)") == [
                    "offline", "engine", "patch", "disabled", "wifi", "release"]
                # The Wi-Fi pill reads on its own and fits unclipped, even at 390 px.
                wifi_pill = page.evaluate("""() => {
                  const e = document.querySelector('#device-roster .device-exception[data-problem="wifi"]');
                  return {text: e.textContent.replace(/\\s+/g, ' ').trim(), clipped: e.scrollWidth > e.clientWidth};
                }""")
                assert wifi_pill == {"text": "⚠ Wi-Fi differs", "clipped": False}, (width, wifi_pill)
                # Header height is measured by ResizeObserver. Wait for that
                # update after switching between phone and desktop widths.
                page.wait_for_function("""() => {
                  const list = document.getElementById('device-roster').getBoundingClientRect();
                  return [...document.querySelectorAll('#device-roster .device-exception')].every(e => {
                    const r = e.getBoundingClientRect(); return r.top >= list.top && r.bottom <= list.bottom;
                  });
                }""", timeout=5000)
                # Prior row checks leave the pointer over the roster. Keep
                # hover bubbles from obscuring the exception comparison.
                page.mouse.move(0, 0)
                page.evaluate("Tip.hide()")
                page.screenshot(path=str(destination / f"roster-exceptions-{theme}-{width}.png"))
    finally:
        page.evaluate("""() => {
          const saved = window.reviewRosterSaved;
          installation=saved.installation; selected=saved.selected; selectedSeat=saved.selectedSeat;
          deviceSort=saved.deviceSort; deviceFilter=saved.deviceFilter;
          delete window.reviewRosterSaved;
          render();
        }""")


def main():
    failures = []

    def check(label, condition, detail=""):
        print(("PASS " if condition else "FAIL ") + label + (f" — {detail}" if detail and not condition else ""))
        if not condition:
            failures.append(label)

    with tempfile.TemporaryDirectory(prefix="bopos-roster-") as root:
        patches, assets, state, manifest = write_roster_fixture(root)
        host = physical_host()
        http_port = free_port(socket.SOCK_STREAM)
        report_port = free_port(socket.SOCK_DGRAM)
        command_port = free_port(socket.SOCK_DGRAM, host)
        # Private input and stream ports, so a dashboard already running on
        # this machine (5551/5552) does not stop this one starting.
        input_port = free_port(socket.SOCK_DGRAM)
        stream_port = free_port(socket.SOCK_DGRAM)
        base = f"http://127.0.0.1:{http_port}"
        peer = RosterPeers(host, command_port, report_port, manifest)
        with (Path(root) / "dashboard.log").open("w") as output:
            dashboard = launch_dashboard([
                sys.executable, str(ROOT / "dashboard/server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(report_port), "--send-port", str(command_port),
                "--input-port", str(input_port), "--stream-port", str(stream_port),
                "--osc-target", host, "--data-dir", data_root(str(state)),
                "--assets-dir", str(assets), "--patches-dir", str(patches),
                "--public-url", base,
            ], cwd=ROOT, stdout=output, stderr=subprocess.STDOUT)
            try:
                peer.start(); wait_http(base, dashboard)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    # These journeys inspect content using saved open-fold preferences.
                    page.add_init_script("""for (const name of ['identity']) {
                        localStorage.setItem('bopos-fold:device.' + name, '1');
                    }""")
                    page.goto(base + "#devices")
                    page.wait_for_function(
                        "uids => uids.every(uid => installation.devices?.[uid]?.online)", arg=UIDS)

                    by_name = ["Abel Fern", "Bea Lark", "Cara Moss", "Dora Vale"]
                    check("the roster sorts by name by default",
                          page.locator("#device-sort").input_value() == "name"
                          and roster(page) == by_name, repr(roster(page)))
                    seen = set()
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        seen.add(tuple(roster(page)))
                        time.sleep(0.1)
                    check("heartbeats arriving in a rotating order never move a row",
                          seen == {tuple(by_name)}, repr(seen))

                    dora = '[data-uid="02:53:49:4d:00:13"] .heartbeat-blip.pulse'
                    page.wait_for_selector("#assigned " + dora, state="attached")
                    check("a heartbeat pulses the Seat row; the physical roster stays quiet",
                          page.locator("#device-roster .heartbeat-blip").count() == 0)
                    peer.quiet = True
                    page.wait_for_timeout(900)
                    page.locator("#device-roster .device-row").nth(2).click()
                    page.wait_for_timeout(50)
                    pulsing = page.locator(".heartbeat-blip.pulse").count()
                    check("selecting a device flashes no heartbeat when none arrived",
                          pulsing == 0, f"{pulsing} pulsing")
                    peer.quiet = False

                    page.locator("#device-sort").select_option("seat")
                    check("seat order puts bound seats first, by id, then unbound by name",
                          roster(page) == ["Dora Vale", "Abel Fern", "Bea Lark", "Cara Moss"],
                          repr(roster(page)))
                    page.locator("#device-sort").select_option("signal")
                    check("signal order puts the strongest first and unreported last",
                          roster(page) == ["Bea Lark", "Cara Moss", "Abel Fern", "Dora Vale"],
                          repr(roster(page)))
                    page.locator("#device-filter").select_option("unbound")
                    check("the show filter still applies within the chosen order",
                          roster(page) == ["Bea Lark", "Cara Moss"], repr(roster(page)))
                    page.locator("#device-filter").select_option("all")

                    page.reload()
                    page.wait_for_function(
                        "uids => uids.every(uid => installation.devices?.[uid]?.online)", arg=UIDS)
                    check("the chosen order survives a reload",
                          page.locator("#device-sort").input_value() == "signal"
                          and roster(page) == ["Bea Lark", "Cara Moss", "Abel Fern", "Dora Vale"],
                          repr(roster(page)))

                    page.set_viewport_size({"width": 390, "height": 844})
                    page.wait_for_timeout(100)
                    check("the roster controls fit a phone width",
                          page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    # Signal bars draw a reading or nothing: a wired or unreported
                    # node shows no ghost bars that would read as lost signal.
                    bars = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#device-roster .device-row')]
                      .map(r => [r.querySelector('strong').textContent,
                                 [r.querySelectorAll('.device-signal i').length,
                                  r.querySelectorAll('.device-signal i.filled').length]]))""")
                    check("a wired or unreported node draws no signal bars",
                          bars["Dora Vale"] == [0, 0], repr(bars))
                    check("a node with a reading draws four bars, filled by strength",
                          bars["Bea Lark"] == [4, 4] and bars["Cara Moss"] == [4, 4]
                          and bars["Abel Fern"] == [4, 2], repr(bars))
                    # Shutdown All keeps clear of the three recoverable fleet actions
                    # (ux-1 danger rank), wherever the sidebar sits.
                    for width in (1440, 390):
                        page.set_viewport_size({"width": width, "height": 844})
                        page.wait_for_timeout(100)
                        gaps = page.evaluate("""() => {
                          const box = s => document.querySelector('.fleet-actions ' + s).getBoundingClientRect();
                          const icons = [...document.querySelectorAll('.fleet-actions .icon-button')]
                            .map(e => e.getBoundingClientRect());
                          return {iconGap: icons[1].left - icons[0].right,
                                  shutdownGap: box('[data-all=shutdown]').left - icons[2].right,
                                  sameRow: Math.abs(box('[data-all=shutdown]').top - icons[2].top) < 8};
                        }""")
                        check(f"Shutdown All sits well apart from the safe fleet actions at {width}px",
                              gaps["sameRow"] and gaps["shutdownGap"] >= 4 * max(gaps["iconGap"], 1),
                              repr(gaps))
                    page.set_viewport_size({"width": 390, "height": 844})
                    # Exercise the exception hierarchy with concurrent facts; the
                    # network fixture cannot deterministically produce all faults.
                    ranked = page.evaluate("""() => {
                      const saved = installation.devices;
                      installation.devices = {
                        a: {report:{release:'1.0.0'}}, b: {report:{release:'1.0.0'}},
                        c: {report:{release:'0.9.0'}}
                      };
                      const bad = {online:false, engine_alive:0, patch_badge:'failed',
                        patch_switch:{reason:'test failure'}, device_enabled:false,
                        wifi_sync:'differs', report:{release:'0.9.0', wifi:{managed:true}}};
                      const all = deviceProblems(bad);
                      const neutral = ['unknown','unset','switching','stale_unverified'].map(patch_badge =>
                        deviceProblems({online:true, engine_alive:1, patch_badge}).length);
                      const tip = deviceRosterTip(bad, null, all);
                      installation.devices = saved;
                      return {keys:all.map(p=>p.key), neutral, tip};
                    }""")
                    check("concurrent problems rank offline, engine, patch, disabled, Wi-Fi, release",
                          ranked["keys"] == ["offline", "engine", "patch", "disabled", "wifi", "release"], repr(ranked))
                    check("unknown, unset, switching and unverified patch identity stay neutral",
                          ranked["neutral"] == [0, 0, 0, 0])
                    check("the Wi-Fi exception pill reads \"Wi-Fi differs\" without its tooltip",
                          page.evaluate("""() => {
                              const d = {online:true, engine_alive:1, patch_badge:'current', wifi_sync:'differs',
                                         report:{wifi:{managed:true}}};
                              return deviceProblems(d).find(p => p.key === 'wifi').label;
                          }""") == "Wi-Fi differs")
                    unanswered = page.evaluate("""() => {
                      const saved = installation;
                      const d = {uid:'unanswered-test', online:true, engine_alive:1,
                        patch_badge:'unanswered', fetch:{'patch:alpha':'unanswered'}, patches:[]};
                      installation = {...saved, devices:{[d.uid]:d},
                        seats:{0:{id:0, bound:d.uid}}, fleet_patch:{name:'alpha'}};
                      try {
                        const host = document.createElement('div');
                        host.innerHTML = patchDiagnostics(d);
                        document.body.append(host);
                        try {
                          const badge = host.querySelector('.patch-badge');
                          return {problem:deviceProblems(d).some(p=>p.key==='patch'),
                            label:badge.textContent, summary:fleetPatchSummary(),
                            remedy:host.textContent.includes('Use Update patch to retry.'),
                            enabled:!host.querySelector('#fleet-patch-retry').disabled,
                            tone:getComputedStyle(badge).color};
                        } finally { host.remove(); }
                      } finally { installation = saved; }
                    }""")
                    check("unanswered fetch is a patch problem with an enabled Update patch remedy",
                          unanswered["problem"] and unanswered["label"] == "unanswered"
                          and unanswered["remedy"] and unanswered["enabled"]
                          and "1 unanswered" in unanswered["summary"], repr(unanswered))
                    waiting = page.evaluate("""() => {
                      const saved = installation;
                      const make = (phase) => ({uid:'waiting-test', online:true, engine_alive:1,
                        patch_badge:'switching', fetch:{'patch:alpha':phase}, patches:[],
                        patch_switch:{patch:'alpha', status:'waiting'}});
                      try {
                        const out = {};
                        for (const phase of ['sent', 'queued']) {
                          const d = make(phase);
                          installation = {...saved, devices:{[d.uid]:d},
                            seats:{0:{id:0, bound:d.uid}}, fleet_patch:{name:'alpha'}};
                          const host = document.createElement('div');
                          host.innerHTML = patchDiagnostics(d);
                          document.body.append(host);
                          try {
                            out[phase] = {label:host.querySelector('.patch-badge').textContent,
                              waiting:host.textContent.includes('Waiting for fetch acknowledgement.'),
                              retryText:host.textContent.includes('Use Update patch to retry.'),
                              problem:deviceProblems(d).some(p=>p.key==='patch')};
                          } finally { host.remove(); }
                        }
                        return out;
                      } finally { installation = saved; }
                    }""")
                    check("a held switch reads switching with the waiting note until the fetch is acknowledged",
                          waiting["sent"]["label"] == "switching" and waiting["sent"]["waiting"]
                          and not waiting["sent"]["retryText"] and not waiting["sent"]["problem"]
                          and waiting["queued"]["label"] == "switching"
                          and not waiting["queued"]["waiting"], repr(waiting))
                    silent_switch = page.evaluate("""() => {
                      const saved = installation;
                      const d = {uid:'silent-switch-test', online:true, engine_alive:1,
                        patch_badge:'unanswered', fetch:{}, patches:[{name:'previous', active:true}],
                        patch_switch:{patch:'alpha', status:'unanswered'}};
                      installation = {...saved, devices:{[d.uid]:d},
                        seats:{0:{id:0, bound:d.uid}}, fleet_patch:{name:'alpha'}};
                      try {
                        const host = document.createElement('div');
                        host.innerHTML = patchDiagnostics(d);
                        document.body.append(host);
                        try {
                          return {label:host.querySelector('.patch-badge').textContent,
                            text:host.querySelector('#patch-diagnostics > p').textContent,
                            problem:deviceProblems(d).some(p=>p.key==='patch'),
                            enabled:!host.querySelector('#fleet-patch-retry').disabled};
                        } finally { host.remove(); }
                      } finally { installation = saved; }
                    }""")
                    check("an unacknowledged switch reads unanswered with its own retry note",
                          silent_switch["label"] == "unanswered" and silent_switch["problem"]
                          and silent_switch["enabled"]
                          and "No switch acknowledgement received. Use Update patch to retry." in silent_switch["text"]
                          and "fetch acknowledgement" not in silent_switch["text"], repr(silent_switch))
                    check("the row tooltip retains every concurrent problem",
                          all(text in ranked["tip"] for text in
                              ("Offline:", "Engine stopped:", "test failure", "Device disabled:",
                               "Wi-Fi list: differs", "fleet majority 1.0.0")), ranked["tip"])
                    for width in (1440, 1024, 390):
                        page.set_viewport_size({"width": width, "height": 900})
                        fits = page.evaluate("""() => [...document.querySelectorAll('#device-roster .device-row')].every(e => {
                          const n=e.querySelector('strong'), r=n.getBoundingClientRect();
                          return getComputedStyle(n).whiteSpace==='nowrap' && r.width > 60 && e.getBoundingClientRect().height <= 66;
                        })""")
                        check(f"{width}px rows keep a single name line in two quiet lines", fits)
                    pills = page.evaluate("""() => {
                      const saved = installation.devices;
                      installation.devices = {a: {uid:'a', online:true, engine_alive:1, wifi_sync:'needs passphrase',
                        patch_badge:'current', device_enabled:true, report:{release:'1.0.0', wifi:{managed:true}}}};
                      render();
                      const pill = document.querySelector('#device-roster .device-exception');
                      const out = {size: parseFloat(getComputedStyle(pill).fontSize), clipped: pill.scrollWidth > pill.clientWidth,
                                   seat: parseFloat(getComputedStyle(document.querySelector('#device-roster .device-binding-badge')).fontSize)};
                      installation.devices = saved; render();
                      return out;
                    }""")
                    check("the exception pill reads at 11px, the Seat line's size, and the longest label still fits",
                          pills["size"] >= 11 and pills["size"] >= pills["seat"] and not pills["clipped"], repr(pills))
                    if os.environ.get("BOPOS_ROSTER_SCREENSHOTS"):
                        peer.quiet = True
                        page.wait_for_timeout(900)
                        capture_exception_roster(page, os.environ["BOPOS_ROSTER_SCREENSHOTS"])
                        peer.quiet = False
                        check("all six exception kinds fit the review captures in both themes", True)
                    check("the roster emitted no page errors", not errors, repr(errors))
                    browser.close()
            finally:
                peer.close(); stop(dashboard)
    if failures:
        raise SystemExit(f"{len(failures)} roster check(s) failed")
    print("Device roster sort checks passed")


if __name__ == "__main__":
    main()
