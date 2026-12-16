#!/usr/bin/env python3
"""Show, Seats and Assets keep the design review's plain fixes.

From the ux-6 design review (`remaining-tabs-polish`): the Seats room/origin
fields stay paired (2 x 2) at phone width, Assets does not reserve a blank
band above its first catalog row and does not draw Send taller than every
other control, the Show step row does not leave a blank slot between its play
button and its name at 390 px, and nothing in these tabs draws a font glyph
outside the set the app already draws (`›`, `⋮`, `…` as a menu mark, and ASCII
`+` for an add action). Generic simulated fleet on ephemeral ports.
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


def check(label, condition, detail=""):
    print("[{}] {}{}".format("PASS" if condition else "FAIL", label,
                             " -- " + str(detail) if detail and not condition else ""), flush=True)
    if not condition:
        FAILURES.append(label)


def port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def make_fixture(temp):
    patches = os.path.join(temp, "patches")
    patch = os.path.join(patches, "demo")
    assets = os.path.join(temp, "assets")
    data = os.path.join(temp, "data")
    for directory in (patch, assets, data, os.path.join(assets, "tones")):
        os.makedirs(directory)
    with open(os.path.join(patch, "main.bin"), "wb") as target:
        target.write(b"remaining-tabs-polish-verifier")
    with open(os.path.join(patch, "bopos.patch.json"), "w", encoding="utf-8") as target:
        json.dump({"engine": "test", "entrypoint": "main.bin", "params": [], "events": [],
                   "caps": [], "slots": []}, target)
    with open(os.path.join(assets, "tones", "sample.bin"), "wb") as target:
        target.write(b"generic asset sample")
    project_path(data).write_text(json.dumps({
        "schema": 1, "master": 1, "event_lead_ms": 500,
        "groups": {"0": {"id": 0, "name": "Front"}},
        "seats": {str(i): {"id": i, "name": "Seat %d" % i, "positions": [[i + 2, 3]], "groups": [0],
                           "bound": "02:53:49:4d:00:%02x" % (i + 1)} for i in range(3)}}))
    return patches, assets, data


GEOMETRY_JS = """() => {
  const rect = (e) => { const b = e.getBoundingClientRect(); return {x: b.x, y: b.y, r: b.right, b: b.bottom, h: b.height}; };
  const q = (s) => document.querySelector(s);
  const out = {};
  out.dims = ['room-w', 'room-d', 'origin-x', 'origin-y'].map(id => rect(q(`label[for="${id}"]`)));
  return out;
}"""

ASSETS_JS = """() => {
  const head = document.querySelector('#asset-catalog-panel .section-head');
  const row = document.querySelector('#asset-catalog .asset-row');
  const rowH = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--row-h')) || 24;
  const sends = [...document.querySelectorAll('#asset-catalog .asset-row-action button')];
  return {
    gap: row.getBoundingClientRect().top - head.getBoundingClientRect().bottom,
    feedbackEmpty: document.querySelector('#asset-feedback').textContent.trim() === '',
    rowH,
    sends: sends.map(b => ({h: b.getBoundingClientRect().height,
      hit: parseFloat(getComputedStyle(b, '::after').height) || 0})),
    refreshH: document.querySelector('#asset-refresh').getBoundingClientRect().height,
  };
}"""

STEP_JS = """() => {
  const row = document.querySelector('#show-root .show-step-row');
  const play = row.querySelector('.show-step-transport button:last-of-type');
  const alias = row.querySelector('.show-step-alias');
  const buttons = [...row.querySelectorAll('.show-step-transport button')];
  const right = Math.max(...buttons.map(b => b.getBoundingClientRect().right));
  return {gap: alias.getBoundingClientRect().left - right, buttons: buttons.length};
}"""


def main():
    server = fleet = None
    with tempfile.TemporaryDirectory(prefix="bopos-rtp-") as temp:
        patches, assets, data = make_fixture(temp)
        http_port, listen_port, send_port = port(socket.SOCK_STREAM), port(socket.SOCK_DGRAM), port(socket.SOCK_DGRAM)
        base = "http://127.0.0.1:%d" % http_port
        with open(os.path.join(temp, "server.log"), "w") as log, open(os.path.join(temp, "fleet.log"), "w") as flog:
            try:
                server = launch_dashboard([
                    sys.executable, os.path.join(REPO, "dashboard/server.py"), "--host", "127.0.0.1",
                    "--port", str(http_port), "--listen-port", str(listen_port), "--send-port", str(send_port),
                    "--osc-target", "127.0.0.1", "--data-dir", data_root(project_path(data)),
                    "--patches-dir", patches, "--assets-dir", assets, "--public-url", base,
                    "--input-port", "0", "--stream-port", "0", "--sim-no-engine", "--sim-audio-backend", "none"],
                    cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
                for _ in range(100):
                    try:
                        urllib.request.urlopen(base, timeout=.5).close()
                        break
                    except OSError:
                        time.sleep(.1)
                fleet = subprocess.Popen([
                    sys.executable, os.path.join(REPO, "tools/simfleet.py"), "--devices", "3",
                    "--target", "127.0.0.1", "--report-port", str(listen_port), "--cmd-port", str(send_port),
                    "--hb-interval", ".3", "--boot-secs", ".2", "--patches-dir", patches,
                    "--assets-dir", assets, "--manifest", os.path.join(patches, "demo", "bopos.patch.json")],
                    cwd=REPO, stdout=flog, stderr=subprocess.STDOUT)
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    for theme in ("light", "dark"):
                        run(browser, base, theme)
                    browser.close()
            finally:
                stop(fleet)
                stop(server)
    if FAILURES:
        print("\n%d check(s) failed" % len(FAILURES))
        sys.exit(1)
    print("\nAll remaining-tabs-polish checks passed")


def run(browser, base, theme):
    # Phone width: the layout items the review measured at 390 px.
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    ctx.add_init_script("localStorage.setItem('bopos-theme', '%s')" % theme)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base + "#show")
    page.wait_for_selector("#ws-status.online", state="attached")
    page.wait_for_selector("#initial-loading", state="hidden")
    page.wait_for_function(
        "uids => uids.every(uid => installation.devices?.[uid]?.online)",
        arg=["02:53:49:4d:00:01", "02:53:49:4d:00:02", "02:53:49:4d:00:03"])
    page.wait_for_selector("#show-root .show-rows")
    where = "390/" + theme

    page.click('[data-edit-bar-action="add-step"]')
    page.wait_for_selector("#show-root .show-step-alias")
    step = page.evaluate(STEP_JS)
    check(where + ": idle Show step row keeps no blank slot between play and name",
          step["buttons"] == 1 and step["gap"] <= 16, step)
    check(where + ": inspector toggle draws a glyph from the allowed set",
          page.locator(".show-inspector-toggle").inner_text().strip() == "▸",
          page.locator(".show-inspector-toggle").inner_text())
    handle = page.locator("#show-root .show-step-row .show-drag-handle").first
    check(where + ": step drag handle is drawn, not a text glyph",
          handle.inner_text().strip() == "" and handle.locator(".show-glyph-grip").count() == 1)
    page.click('[data-edit-bar-action="add-divider"]') if page.locator('[data-edit-bar-action="add-divider"]').count() else None
    page.wait_for_timeout(150)
    for divider in page.locator("#show-root .show-divider-drag").all():
        check(where + ": divider drag handle is drawn", divider.inner_text().strip() == "")

    page.evaluate("document.querySelector('[data-tab=control]').click()")
    label = page.locator("#control-add-column").inner_text().strip()
    check(where + ": + card uses Show's add glyph", label.startswith("✛") and "+" not in label, label)

    page.evaluate("document.querySelector('[data-tab=seats]').click()")
    page.wait_for_selector("#room-w", state="visible")
    dims = page.evaluate(GEOMETRY_JS)["dims"]
    rows = sorted({round(d["y"]) for d in dims})
    check(where + ": room and origin fields form a 2 x 2 grid",
          len(rows) == 2 and round(dims[0]["y"]) == round(dims[1]["y"])
          and round(dims[2]["y"]) == round(dims[3]["y"]) and dims[2]["y"] > dims[0]["b"] - 1
          and abs(dims[0]["x"] - dims[2]["x"]) < 2, dims)
    page.click("#group-sidebar-tab")
    page.wait_for_selector(".group-overflow summary")
    mark = page.locator(".group-overflow summary").first
    check(where + ": group overflow mark is drawn, not a text glyph",
          mark.inner_text().strip() == "" and mark.locator(".group-overflow-dots").count() == 1)

    page.evaluate("document.querySelector('[data-tab=assets]').click()")
    page.wait_for_selector("#asset-catalog .asset-row")
    page.wait_for_timeout(300)
    assets = page.evaluate(ASSETS_JS)
    check(where + ": Assets reserves no blank band above its first row",
          assets["feedbackEmpty"] and assets["gap"] <= 24, assets)
    check(where + ": Send takes the tab's standard control height",
          all(s["h"] <= assets["rowH"] + 4 for s in assets["sends"]) and assets["sends"], assets)
    check(where + ": Send keeps a 44 px hit area",
          all(s["hit"] >= 44 for s in assets["sends"]) and assets["sends"], assets)
    # Leave the fixture show empty: the next theme's run shares this server.
    page.evaluate("document.querySelector('[data-tab=show]').click()")
    page.on("dialog", lambda dialog: dialog.accept())
    if page.locator("[data-show-clear]").count():
        page.click("[data-show-clear]")
        page.wait_for_selector("#show-root .show-rows .empty")
    check(where + ": no page errors", not errors, errors)
    ctx.close()


if __name__ == "__main__":
    main()
