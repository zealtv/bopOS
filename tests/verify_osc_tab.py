#!/usr/bin/env python3
"""The OSC reference tab on a real dashboard with private ports.

Generated from the fleet patch, regenerated from the edited patch in Patch
Edit, and live: real UDP to the input port shows a rejection and a clamp
without a reload.
"""
from dashboard_process import launch_dashboard
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright
from pythonosc.udp_client import SimpleUDPClient

sys.dont_write_bytecode = True
from project_fixture import data_root, project_path
from verify_manifest_param_visibility import FAILURES, ROOT, check, free_port, stop, wait_http


def write_patch(temp, name, params, events):
    folder = os.path.join(temp, "patches", name)
    os.makedirs(folder)
    with open(os.path.join(folder, "main.bin"), "wb") as target:
        target.write(b"osc-tab")
    with open(os.path.join(folder, "bopos.patch.json"), "w", encoding="utf-8") as target:
        json.dump({"engine": "test", "entrypoint": "main.bin", "caps": [], "slots": [],
                   "params": params, "events": events}, target)


def write_fixture(temp):
    os.makedirs(os.path.join(temp, "assets"))
    write_patch(
        temp, "choir",
        [{"name": "gain", "kind": "float", "min": 0, "max": 1, "default": .5, "description": "Output level"},
         {"name": "colour", "kind": "enum", "options": ["warm", "cool", "bright"], "default": 0},
         {"path": ["synth", "filter"], "name": "cutoff", "kind": "float", "min": 20, "max": 20000, "default": 440},
         {"path": ["synth"], "name": "mix", "kind": "float", "min": 0, "max": 1, "default": .5}],
        [{"name": "play", "path": ["trig"], "description": "Play a clip", "fields": [
            {"name": "clip", "kind": "int", "min": 0, "max": 15, "description": "Which clip to play"},
            {"name": "speed", "kind": "int", "min": 1, "max": 4, "default": 1, "optional": True}]},
         {"name": "hit", "fields": [{"name": "amount", "kind": "float", "min": 0, "max": 1}]}])
    write_patch(temp, "solo", [{"name": "tone", "kind": "float", "min": 0, "max": 1}],
                [{"name": "ping", "fields": []}])
    seats = {str(i): {"id": i, "name": f"Seat {i}", "positions": [[0, 0]],
                      "groups": [], "params": {}} for i in range(2, 62)}
    seats["1"] = {"id": 1, "name": "Finn", "positions": [[1, 1]],
                  "groups": [0], "params": {}}
    state = str(project_path(temp))
    with open(state, "w", encoding="utf-8") as target:
        json.dump({"schema": 1, "name": "OSC tab rig", "patches": ["solo"],
                   "fleet_patch": {"name": "choir", "fingerprint": "a" * 64, "staged_at": time.time()},
                   "groups": {"0": {"id": 0, "name": "spot1"}, "1": {"id": 1, "name": "choir-left"}},
                   "next_group_id": 2,
                   "seats": seats},
                  target)
    return state


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-osc-tab-") as temp:
        state = write_fixture(temp)
        http_port = free_port(socket.SOCK_STREAM)
        input_port = free_port(socket.SOCK_DGRAM)
        query_port = free_port(socket.SOCK_STREAM)
        base_url = f"http://127.0.0.1:{http_port}"
        server_log = open(os.path.join(temp, "server.log"), "w", encoding="utf-8")
        server = launch_dashboard([
            sys.executable, os.path.join(ROOT, "dashboard", "server.py"),
            "--host", "127.0.0.1", "--port", str(http_port),
            "--listen-port", str(free_port(socket.SOCK_DGRAM)),
            "--stream-port", str(free_port(socket.SOCK_DGRAM)),
            "--send-port", str(free_port(socket.SOCK_DGRAM)),
            "--input-port", str(input_port), "--oscquery-port", str(query_port),
            "--osc-target", "127.0.0.1",
            "--data-dir", data_root(state), "--assets-dir", os.path.join(temp, "assets"),
            "--patches-dir", os.path.join(temp, "patches"),
            "--public-url", "http://192.168.4.20:8080", "--sim-no-engine",
        ], cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
        try:
            wait_http(base_url, server)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1400})
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("dialog", lambda dialog: dialog.accept())
                page.goto(base_url)
                page.wait_for_selector("#ws-status.online", state="attached")
                page.click("#tab-button-osc")
                page.wait_for_selector('#osc-addresses .osc-entry[data-osc-plane="e"]')

                def text(selector):
                    return page.locator(selector).inner_text()

                # ---- fleet patch ------------------------------------------
                check("the endpoint shows the configured host and the input port",
                      "192.168.4.20" in text("#osc-endpoint") and str(input_port) in text("#osc-endpoint"),
                      text("#osc-endpoint"))
                check("the endpoint gives the OSCQuery address beside the input's",
                      f"http://192.168.4.20:{query_port}/" in text("#osc-endpoint")
                      and page.locator("#osc-endpoint .osc-copy").count() == 3
                      and page.locator("#osc-endpoint .osc-query-note").count() == 0,
                      text("#osc-endpoint"))
                check("the points card lists /point, with /pt named as the short form",
                      all(name in text("#osc-points") for name in ("/point", "/point/clear"))
                      and "/pt works too" in text("#osc-points"), text("#osc-points"))
                check("the line names the fleet patch", "fleet patch choir" in text("#osc-target"),
                      text("#osc-target"))
                check("the /bop commands are listed",
                      all(name in text("#osc-commands") for name in ("/bop/master", "/bop/mute", "/bop/lead")))
                check("plane marks use the approved explanations",
                      page.locator('.osc-plane-e').first.get_attribute('data-tip') == 'Event: fires once. Its explicit address has /e/.'
                      and page.locator('.osc-plane-p').first.get_attribute('data-tip') == 'Parameter: holds a value. Its explicit address has /p/.')
                event = page.locator('[data-fold="osc.address.e.trig/play"]')
                assert not event.evaluate('e => e.open')
                event.locator(':scope > summary').click()
                check("expanded message starts with its description",
                      event.locator('.fold-body > :first-child').inner_text() == 'Play a clip')
                check("field description follows its argument row",
                      event.locator('.osc-args tbody tr').nth(1).get_attribute('class') == 'osc-arg-desc'
                      and event.locator('.osc-arg-desc').inner_text().strip() == 'Which clip to play')
                check("undescribed message has no description paragraph",
                      page.locator('[data-fold="osc.address.e.hit"] .osc-description').count() == 0)
                expected = [
                    ['0', 'clip', 'i int', '0', '15', '—', 'required', 'clamped; a fraction is rejected'],
                    ['1', 'speed', 'i int', '1', '4', '1', 'optional', 'clamped; a fraction is rejected'],
                ]
                check("argument table uses the approved eight columns",
                      event.locator('.osc-args thead th').all_text_contents() ==
                      ['#', 'Argument', 'Type', 'Min', 'Max', 'Default', 'Required', 'Out of range'])
                table = event.locator('.osc-args tbody tr:not(.osc-arg-desc)').evaluate_all(
                    "rows => rows.map(r => [...r.children].map(c => c.textContent.trim()))")
                check("opening an OSC row shows each fixture argument and its range/default/policy",
                      table == expected, repr(table))
                check("event signature and copyable example use the selected target",
                      '/all/trig/play clip [speed]' in event.inner_text()
                      and event.locator('.osc-example code').inner_text() == '/all/trig/play 0 1')
                for plane, identity in (('e', 'hit'), ('p', 'gain')):
                    row = page.locator(f'[data-fold="osc.address.{plane}.{identity}"]')
                    row.locator(':scope > summary').click()
                    check(f"{plane} identity leads with the short address",
                          f'/all/{identity}' in row.locator(':scope > summary').inner_text()
                          and 'ambiguous' not in row.inner_text())
                check("parameter description belongs to the message alone",
                      page.locator('[data-fold="osc.address.p.gain"] .osc-description').inner_text() == 'Output level'
                      and page.locator('[data-fold="osc.address.p.gain"] .osc-arg-desc').count() == 0)
                colour = page.locator('[data-fold="osc.address.p.colour"]')
                colour.locator(':scope > summary').click()
                page.wait_for_function("localStorage.getItem('bopos-fold:osc.address.p.colour') === '1'")
                check("enum argument lists options and all six automation forms",
                      '0 warm · 1 cool · 2 bright' in colour.inner_text()
                      and colour.locator('.osc-forms tr').count() == 6)
                check("parameter bounds are passed on as sent",
                      'passed on as sent' in colour.inner_text())
                groups = page.locator('.osc-target-groups').evaluate(
                    "e => [...e.children].map(c => c.textContent)")
                check("targets list group names first, followed by their immutable IDs",
                      groups == ['by name', 'by id', '/spot1/', '/g0/', '/choir-left/', '/g1/'], repr(groups))
                picker = page.locator('#osc-target-select')
                check("group picker defaults to name addressing",
                      picker.locator('option[value="spot1"]').text_content() == 'group spot1 · g0')
                page.wait_for_function("document.querySelector('#osc-target-select')?.onchange != null")
                picker.select_option('spot1')
                page.wait_for_function("document.querySelector('[data-fold=\"osc.address.e.trig/play\"] > summary').textContent.includes('/spot1/trig/play')")
                check("target picker rewrites addresses, signatures and examples together",
                      '/spot1/trig/play' in event.locator(':scope > summary').inner_text()
                      and event.locator('.osc-example code').inner_text() == '/spot1/trig/play 0 1'
                      and colour.locator('.osc-form-example code').first.inner_text().startswith('/spot1/colour '),
                      repr([event.locator(':scope > summary').inner_text(), event.locator('.osc-example code').inner_text(), colour.locator('.osc-form-example code').first.inner_text()]))
                picker.select_option('all')
                # ---- live rejections and clamps ----------------------------
                check("the list starts empty", page.locator("#osc-recent .osc-recent-row").count() == 0)
                client = SimpleUDPClient("127.0.0.1", input_port)
                client.send_message("/nobody/trig/play", [1])
                client.send_message("/all/trig/play", [99])
                page.wait_for_function(
                    "() => document.querySelectorAll('#osc-recent .osc-recent-row').length === 2")
                rows = page.locator("#osc-recent .osc-recent-row")
                check("the rejection appears live without a reload",
                      page.locator("#osc-recent .osc-recent-rejection", has_text="unknown target").count() == 1)
                check("the clamp appears live, tagged as a clamp",
                      page.locator("#osc-recent .osc-recent-clamp", has_text="clamped to 15").count() == 1)
                check("the newest entry is first", "/all/trig/play" in rows.nth(0).inner_text())
                check("rows carry the sender", "127.0.0.1" in rows.nth(0).inner_text())

                # ---- Patch Edit regenerates -------------------------------
                page.click("#tab-button-patches")
                page.wait_for_function(
                    "() => document.querySelectorAll('#patch-list .patch-item').length === 2")
                page.click('#patch-list [data-patch="solo"]')
                page.click("#patch-edit")
                page.wait_for_function(
                    "() => installation.supervisor?.mode === 'edit' && installation.editor?.patch === 'solo'")
                page.click("#tab-button-osc")
                page.wait_for_function(
                    "() => document.querySelector('#osc-target').textContent.includes('edited patch solo')")
                check("the edited patch replaces the fleet patch's reference",
                      "ping" in text("#osc-addresses") and "trig/play" not in text("#osc-addresses")
                      and "tone" in text("#osc-addresses") and "colour" not in text("#osc-addresses"))
                page.click("#tab-button-patches")
                page.click("#patch-edit")
                page.wait_for_function("() => installation.supervisor?.mode !== 'edit'")
                page.click("#tab-button-osc")
                page.wait_for_function(
                    "() => document.querySelector('#osc-target').textContent.includes('fleet patch choir')")
                check("leaving Patch Edit restores the fleet patch's reference", "trig/play" in text("#osc-addresses"))

                # ---- phone width -------------------------------------------
                page.set_viewport_size({"width": 390, "height": 900})
                page.locator('[data-fold="osc.address.e.trig/play"] > summary').click()
                time.sleep(.3)
                widths = page.evaluate(
                    "() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]")
                check("no horizontal page scroll at phone width", widths[0] <= widths[1], str(widths))
                check("many Seats wrap within the Targets card",
                      page.locator('.osc-target-seats .osc-target-alt').count() == 61
                      and page.locator('.osc-target-seats').evaluate(
                          'e => e.getBoundingClientRect().height > e.firstElementChild.getBoundingClientRect().height'))
                check("argument table scrolls within the phone row",
                      event.locator('.osc-scroll').first.evaluate('e => e.scrollWidth > e.clientWidth'))
                page.click('#tab-button-control')
                branch = page.locator('#control-column-host .live-card[data-live-scope="all"] [data-param-branch="synth/filter"]')
                branch.wait_for()
                check("Control namespace headings show the full path without indentation",
                      branch.locator(':scope > summary').text_content() == 'synth/filter'
                      and branch.locator(':scope > .live-param-branch-kids').evaluate('e => getComputedStyle(e).marginLeft') == '0px')
                root_order = page.locator('#control-column-host .live-card[data-live-scope="all"] .live-control-section-tree').evaluate(
                    "e => [...e.children].filter(c => c.matches('.live-param,.live-param-event,.live-param-branch')).map(c => c.dataset.paramPath || c.dataset.paramBranch)")
                check("Control renders own entries before child namespaces",
                      root_order == ['hit','gain','colour','trig','synth'], repr(root_order))
                parent = page.locator('#control-column-host .live-card[data-live-scope="all"] [data-param-branch="synth"]')
                synth_order = parent.locator(':scope > .live-param-branch-kids').evaluate(
                    "e => [...e.children].filter(c => c.matches('.live-param,.live-param-branch')).map(c => c.dataset.paramPath || c.dataset.paramBranch)")
                check("nested Control namespaces also put their own entries first",
                      synth_order == ['synth/mix','synth/filter'], repr(synth_order))
                parent.locator(':scope > summary').click()
                check("collapsing a parent hides its child namespaces", not branch.is_visible())
                check("no page errors", not errors, "; ".join(errors))
                browser.close()
        finally:
            stop(server)
            server_log.close()
    if FAILURES:
        print("FAILED: " + "; ".join(FAILURES))
        return 1
    print("OSC tab checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
