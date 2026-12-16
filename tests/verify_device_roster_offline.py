"""Real dashboard and simfleet: unheard bound boxes, fuzzy filter and Forget."""
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright
from dashboard_process import launch_dashboard
from project_fixture import data_root
from verify_ground_and_card import make_fixture, free_port, wait_http, stop_process, REPO, UID_A, UID_B

UID_C = '02:53:49:4d:00:03'


def main():
    with tempfile.TemporaryDirectory(prefix='bopos-offline-roster-') as root:
        state_path = make_fixture(root)
        state = json.loads(Path(state_path).read_text())
        state['seats']['12'] = {'id': 12, 'name': 'North', 'bound': UID_C, 'groups': [], 'params': {}}
        state['device_registry'] = {
            uid: {'alias': alias, 'source': 'custom', 'generator': 2, 'device_enabled': True}
            for uid, alias in ((UID_A, 'Freda Sparks'), (UID_B, 'Niko Cloud'), (UID_C, 'Nina Cloud'))}
        Path(state_path).write_text(json.dumps(state))
        host_root = data_root(state_path)
        http_port, listen_port, send_port = free_port(socket.SOCK_STREAM), free_port(socket.SOCK_DGRAM), free_port(socket.SOCK_DGRAM)
        base = f'http://127.0.0.1:{http_port}'
        dashboard = fleet = None
        with open(Path(root) / 'dashboard.log', 'w') as dashboard_log, open(Path(root) / 'fleet.log', 'w') as fleet_log:
            try:
                dashboard = launch_dashboard([sys.executable, str(Path(REPO) / 'dashboard/server.py'),
                    '--host', '127.0.0.1', '--port', str(http_port), '--listen-port', str(listen_port),
                    '--send-port', str(send_port), '--osc-target', '127.0.0.1', '--data-dir', host_root,
                    '--patches-dir', str(Path(root) / 'patches'), '--assets-dir', str(Path(root) / 'assets'),
                    '--public-url', base], cwd=REPO, stdout=dashboard_log, stderr=subprocess.STDOUT)
                wait_http(base, dashboard)
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                    page.set_default_timeout(10000)
                    errors = []
                    dialogs = []
                    accept = [False]
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    def on_dialog(dialog):
                        dialogs.append(dialog.message)
                        dialog.accept() if accept[0] else dialog.dismiss()
                    page.on('dialog', on_dialog)
                    page.goto(base + '#devices')
                    page.wait_for_selector('#initial-loading', state='hidden')
                    page.wait_for_function('Object.keys(installation.devices).length === 3')
                    assert page.locator('#device-roster .device-row').count() == 3
                    assert page.locator('#device-roster .dot.offline').count() == 3
                    page.locator(f'#device-roster .device-row[data-uid="{UID_B}"]').click()
                    page.wait_for_selector('#device-forget')
                    assert 'Not seen this session' in page.locator('#device-summary').inner_text()
                    print('PASS restart lists every bound box before any heartbeat; no observations invented')

                    fleet = subprocess.Popen([sys.executable, str(Path(REPO) / 'tools/simfleet.py'),
                        '--devices', '1', '--target', '127.0.0.1', '--report-port', str(listen_port),
                        '--cmd-port', str(send_port), '--hb-interval', '0.3', '--boot-secs', '0.2',
                        '--state-dir', str(Path(root) / 'sim-state'),
                        '--manifest', str(Path(root) / 'patches/alpha/bopos.patch.json'),
                        '--patches-dir', str(Path(root) / 'patches'), '--assets-dir', str(Path(root) / 'assets')],
                        cwd=REPO, stdout=fleet_log, stderr=subprocess.STDOUT)
                    page.wait_for_function('uid => installation.devices[uid].online', arg=UID_A)
                    page.locator('#device-name-filter').fill('clo')
                    assert page.locator('#device-roster .device-row').count() == 2
                    assert page.locator('#device-roster .dot.offline').count() == 2
                    # Record redundant value writes, since browser engines may
                    # preserve the caret for some same-value assignments.
                    page.evaluate("""() => {
                      const input = document.querySelector('#device-name-filter');
                      const value = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
                      window.filterValueWrites = 0;
                      Object.defineProperty(input, 'value', {
                        configurable: true,
                        get() { return value.get.call(this); },
                        set(next) { window.filterValueWrites++; value.set.call(this, next); }
                      });
                      input.focus(); input.setSelectionRange(1, 1);
                      render();
                    }""")
                    # An arriving heartbeat must preserve the text filter/caret.
                    page.wait_for_timeout(700)
                    assert page.locator('#device-name-filter').input_value() == 'clo'
                    assert page.locator('#device-roster .device-row').count() == 2
                    assert page.evaluate("document.querySelector('#device-name-filter').selectionStart") == 1
                    assert page.evaluate('window.filterValueWrites') == 0
                    page.keyboard.type('a')
                    assert page.locator('#device-name-filter').input_value() == 'calo'
                    assert page.evaluate("document.querySelector('#device-name-filter').selectionStart") == 2
                    page.locator('#device-name-filter').fill('clo')
                    page.evaluate("delete document.querySelector('#device-name-filter').value")
                    print('PASS heartbeat renders preserve the filter caret and permit editing mid-word')
                    destination = os.environ.get('BOPOS_ROSTER_SCREENSHOTS')
                    if destination:
                        Path(destination).mkdir(parents=True, exist_ok=True)
                        page.mouse.move(0, 0)
                        page.evaluate('Tip.hide()')
                        page.screenshot(path=str(Path(destination) / 'roster-offline-filter.png'))
                    page.locator('#device-filter').select_option('online')
                    assert page.locator('#device-roster .device-row').count() == 0
                    page.locator('#device-filter').select_option('all')
                    page.locator('#device-name-filter').fill('12')
                    assert page.locator('#device-roster .device-row').count() == 1
                    assert page.locator(f'#device-roster [data-uid="{UID_C}"]').count() == 1
                    print('PASS partial name and Seat filters compose with show filter and survive heartbeats')
                    assert page.locator('#device-roster [data-forget-uid], #device-roster button:text-is("Forget")').count() == 0
                    page.locator(f'#device-roster [data-uid="{UID_C}"] .device-roster-name').click()
                    page.wait_for_function('() => !!document.querySelector("#device-forget")?.onclick')
                    order = page.evaluate("""() => [...document.querySelector('#device-forget').parentElement.children]
                        .map(b => b.id === 'device-forget' ? 'forget' : b.dataset.action)""")
                    assert order[:2] == ['forget', 'shutdown'], order
                    print('PASS Forget sits only in the selected device actions, before Shutdown')
                    forget = page.locator('#device-forget')
                    forget.click()
                    assert 'North (Seat 12)' in dialogs[-1]
                    assert page.locator('#device-roster .device-row').count() == 1
                    accept[0] = True
                    forget.click()
                    page.wait_for_function('uid => !installation.devices[uid] && !installation.seats[12].bound', arg=UID_C)
                    assert UID_C not in json.loads((Path(root) / 'devices.json').read_text())
                    page.reload()
                    page.wait_for_selector('#initial-loading', state='hidden')
                    page.wait_for_function('uid => installation.seats[12] && !installation.seats[12].bound && !installation.devices[uid]', arg=UID_C)
                    print('PASS Forget confirms the freed Seat; cancel preserves it; accept persists empty Seat and deleted box')
                    page.set_viewport_size({'width': 390, 'height': 844})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    assert not errors, errors
                    browser.close()
            finally:
                stop_process(fleet)
                stop_process(dashboard)
    print('Offline roster journey passed')


if __name__ == '__main__':
    main()
