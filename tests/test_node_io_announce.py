#!/usr/bin/env python3
"""The node puts its /os/io announcement on the wire.

`IOControl` is tested with a fake `announce` callback, and the dashboard side
with a fed message. This covers the link between them: `bopos.node_io` wires
`announce` into `IOControl`, and a registry the engine reports leaves as one
`/os/io <uid> <json>` broadcast datagram to the dashboard's port.

Browser-free / node-protocol: imports bopos with pyOSC3's server/client faked,
exactly like tests/test_engine_ready_replay.py.
"""

import json
import socket
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[1]
PYTHON = REPO / "python"
if str(PYTHON) not in sys.path:
    sys.path.insert(0, str(PYTHON))

import pyOSC3  # noqa: E402


class FakeServer:
    def __init__(self, _target):
        self.handlers = {}

    def addMsgHandler(self, address, callback):
        self.handlers[address] = callback

    def close(self):
        pass


class FakeClient:
    def connect(self, _target):
        pass

    def send(self, _message):
        pass


pyOSC3.OSCServer = FakeServer
pyOSC3.OSCClient = FakeClient
ORIGINAL_ARGV = sys.argv
sys.argv = ["bopos.py", "unknown"]

import bopos  # noqa: E402

sys.argv = ORIGINAL_ARGV

from pythonosc.osc_message import OscMessage  # noqa: E402

TARGET = "192.0.2.255"
REGISTRY = {
    "bus": 1, "scanned": False, "addresses": [],
    "modules": {"tilt": {"type": "mpu6050", "address": "0x68",
                         "state": "running", "error": None}},
}


class RecordingSocket:
    """Stands in for socket.socket: records options and datagrams."""
    instances = []

    def __init__(self, *_args, **_kwargs):
        self.options = []
        self.datagrams = []
        RecordingSocket.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def setsockopt(self, level, name, value):
        self.options.append((level, name, value))

    def sendto(self, data, destination):
        self.datagrams.append((data, destination))


class NodeIoAnnounceTests(unittest.TestCase):
    def setUp(self):
        RecordingSocket.instances = []
        self.state = types.SimpleNamespace(
            uid="node-a", config={"HB_TARGET": TARGET})
        patcher = mock.patch.object(bopos.socket, "socket", RecordingSocket)
        patcher.start()
        self.addCleanup(patcher.stop)

    def broadcasts(self):
        return [(sock, data, destination)
                for sock in RecordingSocket.instances
                for data, destination in sock.datagrams
                if destination[1] == 5550]

    def test_a_registry_from_the_engine_leaves_as_one_os_io_broadcast(self):
        control = bopos.node_io(self.state)
        control.handle("/io/registry", [json.dumps(REGISTRY)])
        sent = self.broadcasts()
        self.assertEqual(len(sent), 1)
        sock, data, destination = sent[0]
        self.assertEqual(destination, (TARGET, 5550))
        self.assertIn((socket.SOL_SOCKET, socket.SO_BROADCAST, 1), sock.options)
        message = OscMessage(data)
        self.assertEqual(message.address, "/os/io")
        self.assertEqual(message.params[0], "node-a")
        self.assertEqual(json.loads(message.params[1]), REGISTRY)
        self.assertEqual(len(message.params), 2)

    def test_an_unchanged_registry_is_not_announced_again(self):
        control = bopos.node_io(self.state)
        control.handle("/io/registry", [json.dumps(REGISTRY)])
        control.handle("/io/registry", [json.dumps(REGISTRY)])
        self.assertEqual(len(self.broadcasts()), 1)

    def test_without_a_configured_target_it_broadcasts_to_the_whole_lan(self):
        self.state.config = {}
        bopos.node_io(self.state).handle("/io/registry", [json.dumps(REGISTRY)])
        self.assertEqual(self.broadcasts()[0][2], ("255.255.255.255", 5550))


if __name__ == "__main__":
    unittest.main()
