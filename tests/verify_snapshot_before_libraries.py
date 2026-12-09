#!/usr/bin/env python3
"""Real-dashboard browser journey: the first state snapshot renders even when the
page's helper libraries arrive after it (`bug-8-snapshot-before-paramspec`).

`dashboard-events.js` opens the socket and its `state` handler renders the whole
page, then hides `#initial-loading`. The helper libraries `render()` calls into
(`paramspec.js`, `value-box.js`, `precision-field.js`, `param-generator.js`) used
to load several network fetches *after* it, and the event loop is free to
deliver the connect burst during those fetches. While an edit session is active
the first render builds control rows at once, `control-surface.js` threw
`Cannot read properties of undefined (reading 'position')`, and the loading
overlay never cleared: a second browser opened mid-session stayed stuck.

Reproduced deterministically by stalling ONE library's fetch, which is what a
slow connection does on its own. Owned by code surface (dashboard/static/js,
index.html script order).
"""
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from dashboard_process import launch_dashboard
from manifest_editor_fixture import write_fixture
from playwright.sync_api import sync_playwright
from verify_patches_tab import REPO, free_port, stop, wait_http

# Long enough that the burst certainly arrives first; short enough for the suite.
STALL_SECONDS = 1.5
LIBRARIES = ('paramspec.js', 'value-box.js', 'precision-field.js', 'param-generator.js')


def main():
    failures = []
    with tempfile.TemporaryDirectory(prefix='bopos-snapshot-libs-') as temp:
        data, patches, assets, _manifest = write_fixture(temp)
        hp, lp, sp = free_port(socket.SOCK_STREAM), free_port(socket.SOCK_DGRAM), free_port(socket.SOCK_DGRAM)
        base = f'http://127.0.0.1:{hp}'
        with open(Path(temp) / 'server.log', 'w') as log:
            server = launch_dashboard([sys.executable, str(Path(REPO) / 'dashboard/server.py'),
                '--host', '127.0.0.1', '--port', str(hp), '--listen-port', str(lp), '--send-port', str(sp),
                '--osc-target', '127.0.0.1', '--data-dir', data, '--patches-dir', patches, '--assets-dir', assets,
                '--public-url', base, '--input-port', '0', '--stream-port', '0', '--sim-no-engine',
                '--sim-audio-backend', 'none'], cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
            try:
                wait_http(base, server)
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    editor = browser.new_page(viewport={'width': 1440, 'height': 900})
                    editor.set_default_timeout(10000)
                    editor.on('dialog', lambda dialog: dialog.accept())
                    editor.goto(base + '#patches')
                    editor.wait_for_selector('#ws-status.online', state='attached')
                    editor.wait_for_selector('#manifest-controls .manifest-param')
                    editor.wait_for_selector('#patch-edit:not([disabled])')
                    editor.locator('#patch-edit').click()
                    editor.wait_for_function('installation.editor?.active === true')

                    for library in LIBRARIES:
                        # A second browser joins the live edit session with one
                        # library stalled.
                        context = browser.new_context(viewport={'width': 1440, 'height': 900})
                        page = context.new_page()
                        errors = []
                        page.on('pageerror', lambda error, sink=errors: sink.append(str(error)))
                        page.route(f'**/js/{library}', lambda route: (time.sleep(STALL_SECONDS), route.continue_()))
                        page.goto(base + '#patches')
                        page.wait_for_selector('#ws-status.online', state='attached')
                        # Bounded: a guard must not hang on the regression.
                        try:
                            page.wait_for_function("document.querySelector('#initial-loading').hidden",
                                                   timeout=8000, polling=100)
                            cleared = True
                        except Exception:
                            cleared = False
                        rows = page.locator('#manifest-controls .manifest-param').count() if cleared else 0
                        ok = cleared and rows > 0 and not errors
                        print(f"[{'PASS' if ok else 'FAIL'}] snapshot ahead of {library}: overlay cleared={cleared}, "
                              f"manifest rows={rows}, page errors={errors}", flush=True)
                        if not ok:
                            failures.append(library)
                        context.close()

                    # Remote (/facilitator) opens its socket in its own last script, after every
                    # library, so no stall may leave its overlay up either.
                    for script in ('paramspec.js', 'control-column.js', 'installation-notice.js'):
                        context = browser.new_context(viewport={'width': 390, 'height': 844})
                        page = context.new_page()
                        errors = []
                        page.on('pageerror', lambda error, sink=errors: sink.append(str(error)))
                        page.route(f'**/js/{script}', lambda route: (time.sleep(STALL_SECONDS), route.continue_()))
                        page.goto(base + '/facilitator')
                        try:
                            page.wait_for_function("document.querySelector('#initial-loading').hidden",
                                                   timeout=8000, polling=100)
                            cleared = True
                        except Exception:
                            cleared = False
                        ok = cleared and not errors
                        print(f"[{'PASS' if ok else 'FAIL'}] Remote, {script} stalled: overlay cleared={cleared}, "
                              f"page errors={errors}", flush=True)
                        if not ok:
                            failures.append('remote ' + script)
                        context.close()

                    # Defence in depth: a render that throws still clears the overlay.
                    context = browser.new_context(viewport={'width': 1440, 'height': 900})
                    page = context.new_page()
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.route('**/js/paramspec.js', lambda route: route.fulfill(
                        content_type='text/javascript',
                        body='window.ParamSpec={parse(){},totalDuration(){},phaseAnchor(){},'
                             'shapeFraction(){},position(){throw new Error("injected render failure")}};'))
                    page.goto(base + '#patches')
                    page.wait_for_selector('#ws-status.online', state='attached')
                    try:
                        page.wait_for_function("document.querySelector('#initial-loading').hidden",
                                               timeout=8000, polling=100)
                        cleared = True
                    except Exception:
                        cleared = False
                    surfaced = any('injected render failure' in e for e in errors)
                    ok = cleared and surfaced
                    print(f"[{'PASS' if ok else 'FAIL'}] a throwing render clears the overlay and still reports: "
                          f"cleared={cleared}, error surfaced={surfaced}", flush=True)
                    if not ok:
                        failures.append('throwing render')
                    context.close()
                    browser.close()
            finally:
                stop(server)
    if failures:
        print(f'\n{len(failures)} library stall(s) failed: {failures}')
        return 1
    print('\nSnapshot-before-library checks passed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
