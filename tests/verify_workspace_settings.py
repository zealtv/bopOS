#!/usr/bin/env python3
"""Settings → Workspace in a real dashboard on a fixture workspace.

The dashboard runs on private ports against a temporary workspace and a
temporary host settings file: nothing here reads or writes the checkout's own
bopos.host.json or any real project.

    ~/.venvs/bopos/bin/python tests/verify_workspace_settings.py [--capture DIR]
"""
import json
import os
import socket
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
sys.dont_write_bytecode = True
sys.path.insert(0, HERE)

from dashboard_process import launch_dashboard  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from project_fixture import data_root, project_path  # noqa: E402
from verify_manifest_param_visibility import free_port, stop, wait_http  # noqa: E402

TIMEOUT = 15000


def write_workspace(root):
    """A workspace with one project, one patch and one asset slot."""
    state = project_path(root)  # <root>/projects/default/project.json
    with open(state, "w", encoding="utf-8") as target:
        json.dump({"schema": 1, "name": "Workspace journey", "patches": [], "groups": {},
                   "next_group_id": 0, "seats": {}}, target)
    data_root(state)  # writes the project's site file
    os.makedirs(os.path.join(root, "host"))
    with open(os.path.join(root, "host", "current-project"), "w", encoding="utf-8") as target:
        target.write("default\n")
    os.makedirs(os.path.join(root, "patches", "tone"))
    with open(os.path.join(root, "patches", "tone", "main.pd"), "w", encoding="utf-8") as target:
        target.write("#N canvas 0 0 100 100 12;\n")
    os.makedirs(os.path.join(root, "assets", "drones"))
    with open(os.path.join(root, "assets", "drones", "a.wav"), "wb") as target:
        target.write(b"\0" * 2048)


def open_settings(browser, base_url, width):
    page = browser.new_page(viewport={"width": width, "height": 1000 if width > 600 else 844})
    page.set_default_timeout(TIMEOUT)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base_url + "#settings")
    page.wait_for_selector("#ws-status.online", state="attached")
    page.wait_for_selector("#initial-loading", state="hidden")
    page.wait_for_selector("#settings-workspace-panel", state="visible")
    return page, errors


def folder_note(page, name):
    return page.inner_text(f'#settings-workspace-panel [data-workspace-folder="{name}"] [data-workspace-note]')


def check_resting(page, workspace):
    page.wait_for_function(
        "() => document.querySelector('#settings-workspace-panel [data-workspace-folder=\"projects\"] "
        "[data-workspace-note]').textContent.includes('project')")
    assert page.inner_text("#settings-workspace-location") == workspace, page.inner_text("#settings-workspace-location")
    source = page.inner_text("#settings-workspace-source").lower()
    assert "from --workspace" in source, source
    shown = {name: page.inner_text(f'#settings-workspace-panel [data-workspace-folder="{name}"] [data-workspace-path]')
             for name in ("projects", "patches", "assets", "host")}
    assert shown == {"projects": "projects/", "patches": "patches/", "assets": "assets/", "host": "host/"}, shown
    assert "1 project ·" in folder_note(page, "projects").lower(), folder_note(page, "projects")
    # tone, plus demo-pd and demo-sc, copied in at start.
    assert "3 patches ·" in folder_note(page, "patches").lower(), folder_note(page, "patches")
    assert "1 slot · 2 kb" in folder_note(page, "assets").lower(), folder_note(page, "assets")
    assert "wi-fi passphrases" in folder_note(page, "host").lower(), folder_note(page, "host")
    # The pd link row: --workspace outside the checkout links to its pd/ in full.
    assert page.is_visible("#settings-workspace-link-row"), "the pd link row is hidden"
    link = page.inner_text("#settings-workspace-link")
    assert link == f"pd → {os.path.join(ROOT, 'pd')}", link
    note = page.inner_text("#settings-workspace-link-note")
    assert note == "linked to this bopOS folder", note
    # The section sits between Dashboard and Event lead; Time server follows.
    order = page.evaluate("""() => [...document.querySelectorAll('#tab-settings > section')].map((s) => s.id)""")
    assert order == ["settings-dashboard-panel", "settings-workspace-panel", "settings-event-panel",
                     "settings-time-panel"], order


def main():
    capture = sys.argv[sys.argv.index("--capture") + 1] if "--capture" in sys.argv else None
    with tempfile.TemporaryDirectory(prefix="bopos-workspace-journey-") as temp:
        workspace = os.path.join(temp, "workspace")
        write_workspace(workspace)
        settings = os.path.join(temp, "settings", "bopos.host.json")
        http_port = free_port(socket.SOCK_STREAM)
        base_url = f"http://127.0.0.1:{http_port}"
        log = open(os.path.join(temp, "server.log"), "w", encoding="utf-8")
        server = launch_dashboard([
            sys.executable, os.path.join(ROOT, "dashboard", "server.py"),
            "--host", "127.0.0.1", "--port", str(http_port),
            "--listen-port", str(free_port(socket.SOCK_DGRAM)),
            "--send-port", str(free_port(socket.SOCK_DGRAM)),
            "--osc-target", "127.0.0.1", "--host-settings", settings,
            "--workspace", workspace, "--public-url", "http://192.168.4.20:8080",
            "--sim-no-engine", "--sim-audio-backend", "none",
        ], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        failed = []
        try:
            wait_http(base_url, server)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                for width, tag in ((1440, "desktop"), (390, "phone")):
                    page, errors = open_settings(browser, base_url, width)
                    try:
                        check_resting(page, workspace)
                        if capture:
                            page.locator("#settings-workspace-panel").screenshot(
                                path=os.path.join(capture, f"workspace-resting-{tag}.png"))
                    except Exception as error:  # report every width, then fail
                        failed.append(f"{tag}: {error}")
                    failed += [f"{tag}: page error {error}" for error in errors]
                    page.close()
                browser.close()
        finally:
            stop(server)
            log.close()
            if failed:
                print(open(os.path.join(temp, "server.log"), encoding="utf-8").read()[-3000:])
            if os.path.exists(settings):
                failed.append("the journey wrote the host settings file without being asked")
    for line in failed:
        print("FAIL", line)
    print("PASS" if not failed else "FAILED")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
