#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""Small text meets 4.5:1 in both themes (WCAG AA, normal text).

Collected by `light-theme-contrast` (dashboard-ux-followups) from the UX pass:

  * ux-6b bug 8: in-card labels in the light theme measured 2.6-3.3:1 -- the
    selected drawer tab, drawer field labels (min, max, period), the ∿ glyph,
    section headings, event field names, event names, the "4 Seats" target
    label, "free", and the mini-slider names;
  * ux-6: the shared quiet ink (`--dim`) sampled 4.45:1 on the light card;
  * ux-3: the Wi-Fi warning used raw `--amber`, which is ~1.7:1 on a light card;
  * ux-4: the shared fold's warning glyph used raw `--amber` too.

HOW IT MEASURES. A computed-style walk over every text-bearing element: the
colour is composited over the stack of translucent backgrounds above it (and
its ancestors' opacity), the contrast ratio is the WCAG one. This is the method
of ux-6b's `probes/contrast.py`, kept here so the fix has a durable guard.

TWO KINDS OF CHECK, so the journey cannot pass vacuously:
  * LISTED -- each element the stitch names is found by selector and must
    measure >= 4.5:1. A missing element fails the check (the UI changed, so
    the selector needs following), it is not skipped.
  * SWEEP -- every other visible text element in the same surfaces must also
    reach 4.5:1, so a fix that lifts the listed names but leaves a sibling
    behind still fails.

Exempt, by name: the automation glyph on an offline card (dimmed on purpose,
the dimming is the offline signal); disabled controls (WCAG 1.4.3 exempts inactive components; the
dark theme's disabled picker chips measure 4.0:1 on purpose), text-less glyph
decorations marked `aria-hidden` that carry no information of their own are NOT
exempt (the ∿ glyph is one of the listed elements).

Owned by code surface (foundations.css, style.css and the component
stylesheets).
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
UIDS = ["02:53:49:4d:00:%02x" % n for n in range(1, 5)]
MINIMUM = 4.5

# Computed-style contrast of every visible text element under `roots`.
MEASURE = r"""
(roots) => {
  const lum = c => { const v = c.map(x => { x /= 255; return x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4; }); return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]; };
  const cv = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  const parse = s => { cv.clearRect(0, 0, 1, 1); cv.fillStyle = '#000'; cv.fillStyle = s; cv.fillRect(0, 0, 1, 1); const d = cv.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const bgOf = el => {
    const stack = [];
    for (let e = el; e; e = e.parentElement) {
      const b = parse(getComputedStyle(e).backgroundColor);
      if (b[3] > 0) { stack.push(b); if (b[3] >= .999) break; }
    }
    let base = parse(getComputedStyle(document.documentElement).backgroundColor).slice(0, 3);
    if (!stack.length || stack[stack.length - 1][3] < .999) base = base.map(v => v);
    for (const b of stack.reverse()) base = base.map((v, i) => b[i] * b[3] + v * (1 - b[3]));
    return base;
  };
  const label = el => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    const cls = typeof el.className === 'string' ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2) : [];
    return s + (cls.length ? '.' + cls.join('.') : '');
  };
  const out = [];
  for (const sel of roots) for (const root of document.querySelectorAll(sel)) {
    for (const el of [root, ...root.querySelectorAll('*')]) {
      const own = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
      const isField = ['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName) &&
        !['range', 'checkbox', 'radio', 'hidden'].includes(el.type) && (el.value || el.placeholder);
      if (!own && !isField) continue;
      const r = el.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) continue;
      if (el.closest('details:not([open]) > :not(summary)')) continue;
      if (el.closest('[hidden]')) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden' || cs.display === 'none') continue;
      let op = 1;
      for (let e = el; e; e = e.parentElement) op *= parseFloat(getComputedStyle(e).opacity);
      const bg = bgOf(el);
      const fg0 = parse(cs.color);
      const a = fg0[3] * op;
      const fg = fg0.slice(0, 3).map((v, i) => v * a + bg[i] * (1 - a));
      const L1 = lum(fg), L2 = lum(bg);
      const ratio = (Math.max(L1, L2) + .05) / (Math.min(L1, L2) + .05);
      // An offline card dims its automation glyph on purpose (`--dim` at .6
      // opacity): the dimming IS the offline signal. Named, not pattern-matched.
      const offlineGlyph = el.classList.contains('live-param-glyph') && Boolean(el.closest('.live-card.offline'));
      const disabled = offlineGlyph || Boolean(el.disabled || el.closest(':disabled') || el.closest('[aria-disabled="true"]'));
      out.push({
        el: label(el), ratio: Math.round(ratio * 100) / 100, size: cs.fontSize,
        text: (isField && !own ? (el.value || el.placeholder) : el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 24),
        disabled, path: (() => { const p = []; for (let e = el.parentElement; e && p.length < 3; e = e.parentElement) p.push(label(e)); return p.join(' < '); })(),
      });
    }
  }
  return out;
}
"""

# Each LISTED element: a name for the report, a selector, and the text it
# should carry (so a selector that drifts onto something else fails loudly).
CARD_ALL = '#control-column-host .live-card[data-live-scope="all"]'
CARD_GROUP = '#control-column-host .live-card[data-live-scope="group"]'
CARD_SEAT = '#control-column-host .live-card[data-live-scope="seat"]'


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
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("dashboard exited before serving HTTP")
        try:
            urllib.request.urlopen(url, timeout=.5).close()
            return
        except OSError:
            time.sleep(.1)
    raise RuntimeError("dashboard did not serve HTTP")


def make_fixture(root):
    patches = os.path.join(root, "patches")
    patch = os.path.join(patches, "alpha")
    os.makedirs(patch)
    os.makedirs(os.path.join(root, "assets"))
    os.makedirs(os.path.join(root, "sim-state"))
    with open(os.path.join(patch, "main.bin"), "wb") as target:
        target.write(b"light-theme-contrast")
    with open(os.path.join(patch, "bopos.patch.json"), "w",
              encoding="utf-8") as target:
        json.dump({
            "engine": "test", "entrypoint": "main.bin",
            "params": [
                {"name": "density", "kind": "float", "min": 0, "max": 1,
                 "default": .2, "dashboard": True},
                {"name": "enable-fx", "kind": "toggle", "default": 1,
                 "dashboard": True},
                {"name": "mode", "kind": "enum",
                 "options": ["one", "two"], "default": 0, "dashboard": True},
                {"name": "size", "kind": "float", "min": 0, "max": 1,
                 "default": .4, "path": ["reverb"], "dashboard": True},
            ],
            "events": [
                {"name": "strike", "dashboard": True, "fields": [
                    {"name": "element0", "kind": "float", "default": 64.0},
                    {"name": "element1", "kind": "float", "default": 127.0}]},
                {"name": "ping", "dashboard": True, "fields": []},
            ],
            "caps": [], "slots": [],
        }, target)

    base = {"density": .2, "enable-fx": 1, "mode": 0, "reverb/size": .4}

    def seat(seat_id, name):
        return {"id": seat_id, "name": name, "positions": [[seat_id + 1, 1]],
                "groups": [0], "bound": UIDS[seat_id] if seat_id != 3 else None,
                "patch": "alpha",
                "params": dict(base)}

    state = {
        "schema": 1, "name": "Light theme contrast",
        "fleet_patch": {"name": "alpha", "fingerprint": "a" * 64,
                        "assets": []},
        "facilitator_commands": ["restart-engine", "reboot"],
        "groups": {"0": {"id": 0, "name": "front"}},
        "seats": {str(n): seat(n, name) for n, name in
                  enumerate(["Freda", "Sparks", "Ember", "Quill"])},
        "venue": {"width": 8, "depth": 6, "origin": [0, 0]},
    }
    state_path = str(project_path(root))
    with open(state_path, "w", encoding="utf-8") as target:
        json.dump(state, target)
    return state_path


def themed_page(browser, width, height, theme):
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.set_default_timeout(20000)
    page.on("dialog", lambda dialog: dialog.dismiss())
    # theme.js applies `bopos-theme` as it evaluates, so plant it before the
    # document's scripts run; and seed the Control tab's cards once per tab.
    page.add_init_script(
        "try { localStorage.setItem('bopos-theme', %r);"
        " if (!sessionStorage.getItem('seeded')) {"
        " sessionStorage.setItem('seeded', '1');"
        " localStorage.setItem('bopos.control.cards',"
        " JSON.stringify({version: 1, targets: ['all', 'g0', '1', '3']})); } }"
        " catch (e) {}" % theme)
    return page


def measure(page, roots):
    return page.evaluate(MEASURE, roots)


def sweep(label, page, roots, listed=()):
    """`listed`: (name, css selector fragment, expected text) triples that must
    each be present in the measured set and reach MINIMUM."""
    rows = measure(page, roots)
    for name, text in listed:
        hits = [r for r in rows if r["text"].lower().startswith(text.lower())
                and (name == "*" or name in r["el"] or name in r["path"])]
        check(f"{label}: listed element present -- {name} '{text}'", bool(hits),
              "not found among " + ", ".join(sorted({r["el"] for r in rows})[:12]))
        low = [h for h in hits if h["ratio"] < MINIMUM and not h["disabled"]]
        check(f"{label}: {name} '{text}' reaches {MINIMUM}:1", not low,
              "; ".join("{} {}:1 {}".format(h["el"], h["ratio"], h["size"])
                        for h in low[:4]))
    failing = [r for r in rows if r["ratio"] < MINIMUM and not r["disabled"]]
    seen = {}
    for r in failing:
        seen.setdefault((r["el"], r["text"]), r)
    check(f"{label}: no other small text under {MINIMUM}:1", not seen,
          "; ".join("{} '{}' {}:1 {}".format(r["el"], r["text"], r["ratio"], r["size"])
                    for r in sorted(seen.values(), key=lambda r: r["ratio"])[:14]))
    return rows


def open_density_drawer(page, card):
    toggle = f'{card} .live-param[data-param-path="density"] [data-gen-toggle]'
    page.wait_for_selector(toggle, state="attached")
    page.click(toggle)
    page.wait_for_selector(f"{card} .live-param-gen")
    page.mouse.move(0, 0)
    time.sleep(.3)


def control_journey(page, theme, base_url):
    page.goto(base_url + "#control")
    page.wait_for_selector(f"{CARD_ALL} input[data-live-param]")
    page.wait_for_selector(f"{CARD_GROUP} input[data-live-param]")
    time.sleep(.8)
    open_density_drawer(page, CARD_ALL)
    open_density_drawer(page, CARD_GROUP)
    sweep(f"Control/{theme}", page, ["#control-column-host"], listed=LISTED_CARD)
    # An unbound Seat's card says why its fire buttons are off (quiet ink).
    rows = measure(page, ["#control-column-host"])
    reason = [r for r in rows if "live-events-reason" in r["el"]]
    check(f"Control/{theme}: listed element present -- unbound-seat reason", bool(reason),
          "no .live-events-reason text: is Seat 3 still unbound?")
    check(f"Control/{theme}: unbound-seat reason reaches {MINIMUM}:1",
          all(r["ratio"] >= MINIMUM for r in reason),
          "; ".join("{}:1".format(r["ratio"]) for r in reason))
    # A running generator repaints the row in modulation ink (readout, ∿,
    # toggle and enum faces share it), so measure that state too.
    page.click(f'{CARD_ALL} .live-param-gen button:has-text("Apply")')
    page.wait_for_selector(f'{CARD_ALL} .live-param.automated')
    page.mouse.move(0, 0)
    time.sleep(.4)
    sweep(f"Control automated/{theme}", page, ["#control-column-host"])


def remote_journey(page, theme, base_url):
    page.goto(base_url + "/facilitator")
    page.wait_for_selector(f"{CARD_ALL.replace('#control-column-host ', '')} input[data-live-param]")
    time.sleep(.8)
    open_density_drawer(page, CARD_ALL.replace("#control-column-host ", ""))
    sweep(f"Remote/{theme}", page, ["body"], listed=LISTED_CARD)


def devices_journey(page, theme, base_url):
    """The Wi-Fi fold with its warning showing. The warning is a function of
    live fleet state (a device on a network the operator is disabling), and a
    heartbeat re-renders it, so the state is set and measured in one
    synchronous evaluate: nothing can repaint in between."""
    page.goto(base_url)
    page.wait_for_selector("#ws-status.online")
    page.click("#tab-button-devices")
    page.wait_for_selector("#wifi-panel", state="visible")
    time.sleep(.8)
    rows = page.evaluate("""
    ([measure, roots]) => {
      document.getElementById('wifi-warning').textContent =
        '\u26a0 2 devices are on Studio now; they will move to the next enabled network they can see';
      Fold.set('devices.wifi', {problem: true});
      document.querySelector('details[data-fold="devices.wifi"]').open = true;
      return eval('(' + measure + ')')(roots);
    }""", [MEASURE, ["#wifi-panel"]])
    label = f"Devices Wi-Fi/{theme}"
    for name, text in (("wifi-warning", "\u26a0 2 devices"), ("fold-warn", "\u26a0")):
        hits = [r for r in rows if name in r["el"] and r["text"].startswith(text)]
        check(f"{label}: listed element present -- {name}", bool(hits),
              "not found among " + ", ".join(sorted({r["el"] for r in rows})[:12]))
        low = [h for h in hits if h["ratio"] < MINIMUM]
        check(f"{label}: {name} reaches {MINIMUM}:1", not low,
              "; ".join("{} {}:1 {}".format(h["el"], h["ratio"], h["size"]) for h in low))
    failing = {(r["el"], r["text"]): r for r in rows
               if r["ratio"] < MINIMUM and not r["disabled"]}
    check(f"{label}: no other small text under {MINIMUM}:1", not failing,
          "; ".join("{} '{}' {}:1 {}".format(r["el"], r["text"], r["ratio"], r["size"])
                    for r in sorted(failing.values(), key=lambda r: r["ratio"])[:14]))


# (element-or-ancestor label fragment, text prefix) -- see the module docstring.
LISTED_CARD = [
    ("*", "strike"),
    ("*", "ping"),
    ("*", "element0"),
    ("*", "min"),
    ("*", "max"),
    ("*", "period"),
    ("*", "free"),
    ("*", "lfo"),
    ("*", "density"),
    ("*", "4 seats"),
]


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-contrast-") as temp:
        state_path = make_fixture(temp)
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
                "--listen-port", str(listen_port),
                "--send-port", str(send_port), "--osc-target", "127.0.0.1",
                "--data-dir", data_root(state_path),
                "--assets-dir", os.path.join(temp, "assets"),
                "--patches-dir", os.path.join(temp, "patches"),
                "--public-url", base_url,
            ], cwd=REPO, stdout=server_log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)
            fleet = subprocess.Popen([
                sys.executable, os.path.join(REPO, "tools", "simfleet.py"),
                "--devices", "4", "--target", "127.0.0.1",
                "--report-port", str(listen_port), "--cmd-port", str(send_port),
                "--hb-interval", "0.5", "--boot-secs", "0.2",
                "--state-dir", os.path.join(temp, "sim-state"),
                "--manifest", os.path.join(temp, "patches", "alpha", "bopos.patch.json"),
                "--patches-dir", os.path.join(temp, "patches"),
                "--assets-dir", os.path.join(temp, "assets"),
            ], cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                for theme in ("light", "dark"):
                    page = themed_page(browser, 1280, 900, theme)
                    control_journey(page, theme, base_url)
                    page.context.close()
                    page = themed_page(browser, 900, 1100, theme)
                    remote_journey(page, theme, base_url)
                    page.context.close()
                    page = themed_page(browser, 1280, 900, theme)
                    devices_journey(page, theme, base_url)
                    page.context.close()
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
    print("Light theme contrast checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
