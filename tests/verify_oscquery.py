#!/usr/bin/env python3
"""The OSCQuery description of the outside input, from a real dashboard on private ports.

Fetches `/`, a subtree, `?HOST_INFO`, `?VALUE`, `?ARGUMENT_NAMES` and a 404 over real HTTP, lints
the whole tree, and shows it follows a value sent to the UDP input. No browser.
"""
from dashboard_process import launch_dashboard
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from pythonosc.udp_client import SimpleUDPClient

sys.dont_write_bytecode = True
from project_fixture import data_root, project_path
from verify_manifest_param_visibility import FAILURES, ROOT, check, free_port, stop, wait_http
import oscquery_lint as lint


def write_fixture(temp):
    folder = os.path.join(temp, "patches", "choir")
    os.makedirs(folder)
    os.makedirs(os.path.join(temp, "assets"))
    with open(os.path.join(folder, "main.bin"), "wb") as target:
        target.write(b"oscquery")
    with open(os.path.join(folder, "bopos.patch.json"), "w", encoding="utf-8") as target:
        json.dump({"engine": "test", "entrypoint": "main.bin", "caps": [], "slots": [], "controls": [
            {"name": "gain", "kind": "float", "min": 0, "max": 1, "default": .5,
             "description": "Output level"},
            {"name": "colour", "kind": "enum", "options": ["warm", "cool", "bright"], "default": 0},
            {"path": ["synth"], "name": "cutoff", "kind": "float", "min": 20, "max": 20000, "default": 440},
            {"name": "label", "kind": "text", "default": "hello"},
            {"name": "ping", "kind": "event", "fields": []},
            {"name": "play", "kind": "event", "path": ["trig"], "fields": [
                {"name": "clip", "kind": "int", "min": 0, "max": 15},
                {"name": "speed", "kind": "int", "min": 1, "max": 4, "default": 1, "optional": True}]},
        ]}, target)
    seats = {str(i): {"id": i, "name": f"Seat {i}", "positions": [[0, 0]],
                      "groups": [], "params": {}} for i in range(2, 12)}
    seats["1"] = {"id": 1, "name": "Finn", "positions": [[1, 1]], "groups": [0], "params": {}}
    state = str(project_path(temp))
    with open(state, "w", encoding="utf-8") as target:
        json.dump({"schema": 1, "name": "OSCQuery rig",
                   "fleet_patch": {"name": "choir", "fingerprint": "a" * 64, "staged_at": time.time()},
                   "groups": {"0": {"id": 0, "name": "spot1"}, "1": {"id": 1, "name": "choir-left"}},
                   "next_group_id": 2, "seats": seats}, target)
    return state


def get(port, target, method="GET"):
    """(status, headers, body bytes) of one real request; error statuses included."""
    request = urllib.request.Request(f"http://127.0.0.1:{port}{target}", method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            return reply.status, dict(reply.headers), reply.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def wait_for(port, target, wanted, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        status, _, body = get(port, target)
        if (status, body and json.loads(body)) == wanted:
            return True
        time.sleep(.1)
    return False


def main():
    with tempfile.TemporaryDirectory(prefix="bopos-oscquery-") as temp:
        state = write_fixture(temp)
        http_port = free_port(socket.SOCK_STREAM)
        input_port = free_port(socket.SOCK_DGRAM)
        query_port = free_port(socket.SOCK_STREAM)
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
            "--patches-dir", os.path.join(temp, "patches"), "--sim-no-engine",
        ], cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
        try:
            wait_http(f"http://127.0.0.1:{http_port}", server)
            status, headers, body = get(query_port, "/")
            check("GET / answers 200 as application/json",
                  status == 200 and headers.get("Content-Type") == "application/json", str(status))
            tree = lint.loads(body.decode("utf-8"))
            counts = lint.lint(tree)
            check("the whole tree passes the lint, every target one shape",
                  counts["targets"] == 14 and counts["overloads"] > 0, str(counts))
            check("targets are all, each group by name and each Seat by number",
                  list(tree["CONTENTS"])[:5] == ["bop", "point", "all", "spot1", "choir-left"]
                  and "1" in tree["CONTENTS"] and "11" in tree["CONTENTS"])
            check("the root names the mode and patch", "Now: Live, patch choir, 11 Seats, 2 groups."
                  in tree["DESCRIPTION"], tree["DESCRIPTION"][:120])
            check("the manifest's description leads its parameter's",
                  tree["CONTENTS"]["all"]["CONTENTS"]["gain"]["DESCRIPTION"]
                  .startswith("Output level, on every Seat"))

            status, _, body = get(query_port, "/spot1")
            check("a subtree is one target", status == 200 and json.loads(body)["FULL_PATH"] == "/spot1")
            status, _, body = get(query_port, "/anywhere?HOST_INFO")
            info = json.loads(body)
            check("HOST_INFO names UDP and the bound input port",
                  status == 200 and info["OSC_PORT"] == input_port and info["OSC_TRANSPORT"] == "UDP"
                  and info["NAME"] == "bopOS", str(info))
            check("HOST_INFO advertises ARGUMENT_NAMES", info["EXTENSIONS"].get("ARGUMENT_NAMES") is True)
            status, _, body = get(query_port, "/1/gain?ARGUMENT_NAMES")
            check("?ARGUMENT_NAMES names each argument",
                  status == 200 and json.loads(body) == {"ARGUMENT_NAMES": ["value"]}, f"{status} {body!r}")
            status, _, body = get(query_port, "/1/gain?VALUE")
            check("?VALUE answers the declared default for a Seat with none stored",
                  status == 200 and json.loads(body) == {"VALUE": [0.5]}, f"{status} {body!r}")
            check("an event has no VALUE: 204", get(query_port, "/1/ping?VALUE")[0] == 204)
            check("an address the tree doesn't list: 404", get(query_port, "/nobody")[0] == 404)
            check("an attribute the server doesn't know: 400", get(query_port, "/1/gain?NOPE")[0] == 400)
            check("HEAD answers headers only", get(query_port, "/", method="HEAD")[2] == b"")
            check("POST is refused and changes nothing",
                  get(query_port, "/bop/mute", method="POST")[0] == 405)
            check("a text parameter's default is its VALUE",
                  json.loads(get(query_port, "/1/label?VALUE")[2]) == {"VALUE": ["hello"]})

            # The tree follows what the UDP input is sent.
            client = SimpleUDPClient("127.0.0.1", input_port)
            client.send_message("/1/gain", [0.2])
            check("a value sent to the UDP input shows in the tree",
                  wait_for(query_port, "/1/gain?VALUE", (200, {"VALUE": [0.2]})))
            check("a group whose Seats now differ publishes no VALUE: 204",
                  wait_for(query_port, "/all/gain?VALUE", (204, b"")))
            client.send_message("/bop/mute", [1])
            check("/bop/mute shows in the tree",
                  wait_for(query_port, "/bop/mute?VALUE", (200, {"VALUE": [1]})))
            client.send_message("/1/gain", ["lfo", "sine", 0, 1, "4s"])
            check("a running LFO leaves its parameter without a VALUE",
                  wait_for(query_port, "/1/gain?VALUE", (204, b"")))
            try:
                lint.lint(lint.loads(get(query_port, "/")[2].decode("utf-8")))
                linted = ""
            except AssertionError as error:
                linted = str(error)
            check("the tree still passes the lint after those changes", not linted, linted)

            # The dashboard's own web UI is untouched by all this.
            check("the web UI still serves on its own port",
                  get(http_port, "/")[0] == 200)
        finally:
            stop(server)
            server_log.close()
    if FAILURES:
        print("FAILED: " + "; ".join(FAILURES))
        return 1
    print("OSCQuery checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
