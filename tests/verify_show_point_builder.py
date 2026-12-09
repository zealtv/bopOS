#!/usr/bin/env python3
from dashboard_process import launch_dashboard
from project_fixture import project_path, data_root
"""Browser journey: the Show tab point builder names /pt fields as contract 4.1 does."""

import json
import random
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

sys.dont_write_bytecode = True


def repo_root():
    for parent in Path(__file__).resolve().parents:
        if (parent / "tools" / "simfleet.py").is_file():
            return parent
    raise RuntimeError("cannot locate repository")


ROOT = repo_root()
FAILURES = []
RESERVED = set()


def check(label, condition, detail=""):
    print(f"[{'PASS' if condition else 'FAIL'}] {label}"
          + (f" -- {detail}" if detail and not condition else ""))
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
    raise RuntimeError("cannot reserve loopback port")


def wait_http(url, process):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("dashboard exited before serving HTTP")
        try:
            urllib.request.urlopen(url, timeout=.5).close()
            return
        except OSError:
            time.sleep(.1)
    raise RuntimeError("dashboard did not serve HTTP")


def stop(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def wait_for(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(.1)
    return False


def make_fixture(root):
    root = Path(root)
    patches = root / "patches"
    assets = root / "assets"
    patch = patches / "alpha"
    patch.mkdir(parents=True)
    assets.mkdir()
    (patch / "main.bin").write_bytes(b"show-point-labels")
    (patch / "bopos.patch.json").write_text(json.dumps(
        {"engine": "test", "entrypoint": "main.bin", "params": [], "events": [],
         "caps": [], "slots": []}))
    state = {"schema": 1, "name": "Point room",
             "fleet_patch": {"name": "alpha", "fingerprint": "a" * 64},
             "groups": {}, "next_group_id": 1, "seats": {}, "device_registry": {}}
    show = {"schema": 1, "name": "points", "items": [{
        "kind": "step", "uid": "11111111", "alias": "pt", "messages": [{
            "kind": "osc", "uid": "aaaaaaaa", "alias": "pt", "address": "/pt",
            # A step saved before the labels changed: id 2, enabled 1.
            "args": [{"type": "i", "value": 2}, {"type": "f", "value": 0.25},
                     {"type": "f", "value": 0.5}, {"type": "f", "value": 1.5},
                     {"type": "i", "value": 1}],
            "target": ["all"]}],
        "duration_s": 1, "play_count": 1, "then_actions": [{"type": "stop"}]}]}
    state_path = project_path(root)
    show_path = state_path.parent / "shows" / "Show.json"
    show_path.parent.mkdir()
    state_path.write_text(json.dumps(state))
    show_path.write_text(json.dumps(show))
    return state_path, show_path, patches, assets


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-show-point-") as temporary:
        state_path, show_path, patches, assets = make_fixture(temporary)
        http_port = free_port(socket.SOCK_STREAM)
        listen_port = free_port(socket.SOCK_DGRAM)
        send_port = free_port(socket.SOCK_DGRAM)
        base_url = f"http://127.0.0.1:{http_port}"
        log_path = Path(temporary) / "server.log"
        log = log_path.open("w", encoding="utf-8")
        server = None
        try:
            server = launch_dashboard([
                sys.executable, str(ROOT / "dashboard" / "server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(listen_port), "--send-port", str(send_port),
                "--osc-target", "127.0.0.1",
                "--data-dir", data_root(state_path),
                "--assets-dir", str(assets), "--patches-dir", str(patches),
                "--public-url", base_url,
            ], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            wait_http(base_url, server)

            def saved_args():
                try:
                    return [(a["type"], a["value"]) for a in json.loads(
                        show_path.read_text())["items"][0]["messages"][0]["args"]]
                except (OSError, ValueError, KeyError, IndexError):
                    return []

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                for attempt in range(3):
                    page.goto(base_url)
                    page.wait_for_selector("#ws-status.online")
                    page.click("#tab-button-show")
                    try:
                        page.wait_for_selector('[data-show-message-focus="aaaaaaaa"]',
                                               state="attached", timeout=10000)
                        break
                    except PlaywrightTimeoutError:
                        if attempt == 2:
                            raise
                        page.reload()
                page.locator('[data-show-message-focus="aaaaaaaa"]').click()
                builder = page.locator('#show-root [data-payload-builder="point"]')
                builder.wait_for()
                labels = [t.strip() for t in builder.locator("label").evaluate_all(
                    "els => els.map(e => e.firstChild.textContent)")]
                check("point builder labels follow contract 4.1",
                      labels == ["id", "x", "y", "radius", "falloff"], repr(labels))
                check("old element/enabled controls are gone",
                      builder.locator('[data-point-field="element"], [data-point-field="enabled"]').count() == 0)
                select = builder.locator('select[data-point-field="falloff"]')
                options = select.locator("option").evaluate_all(
                    "els => els.map(e => [e.value, e.textContent])")
                check("falloff select offers linear, smooth, gauss as 0, 1, 2",
                      options == [["0", "linear"], ["1", "smooth"], ["2", "gauss"]], repr(options))
                check("a saved step's 1 reads as smooth", select.input_value() == "1")
                check("id keeps its saved value", builder.locator('[data-point-field="id"]').input_value() == "2")

                builder.locator('[data-point-field="x"]').fill("0.75")
                builder.locator('[data-point-field="x"]').press("Tab")
                expected = [("i", 2), ("f", 0.75), ("f", 0.5), ("f", 1.5), ("i", 1)]
                check("editing another field keeps wire order, types and the saved falloff",
                      wait_for(lambda: saved_args() == expected), repr(saved_args()))
                select.select_option("2")
                check("choosing gauss saves integer enum 2 in the last slot",
                      wait_for(lambda: saved_args() == [("i", 2), ("f", 0.75), ("f", 0.5), ("f", 1.5), ("i", 2)]),
                      repr(saved_args()))
                check("browser emitted no page errors", not page_errors, repr(page_errors))
                browser.close()
        finally:
            stop(server)
            log.close()
        if FAILURES:
            print("\nserver log tail:\n", log_path.read_text(encoding="utf-8")[-4000:])

    print(f"\n{len(FAILURES)} failure(s)")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
