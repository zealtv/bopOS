#!/usr/bin/env python3
"""Manifests and other JSON that must fit one UDP datagram on the host.

macOS caps a UDP send at ``net.inet.udp.maxdgram`` (9216 bytes by default).
An indented manifest over that cap made the editor's audition die with
``[Errno 40] Message too long``. Its ``/os/params`` reply now carries the
manifest as compact JSON, and a payload that still doesn't fit fails with a
message naming its size and the limit.
"""

import errno
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from pythonosc import osc_message  # noqa: E402

from python import udp_datagram  # noqa: E402
from tools import audition  # noqa: E402

MAC_LIMIT = 9216


class CappedSocket:
    """A socket that refuses sends over ``limit`` bytes, as macOS does."""

    def __init__(self, limit=MAC_LIMIT):
        self.limit = limit
        self.sent = []

    def sendto(self, packet, destination):
        if len(packet) > self.limit:
            raise OSError(errno.EMSGSIZE, "Message too long")
        self.sent.append((packet, destination))
        return len(packet)


def manifest(controls):
    return {
        "engine": "pd",
        "entrypoint": "main.pd",
        "controls": [
            {"name": f"control{index}", "kind": "float", "min": 0, "max": 1,
             "default": 0, "dashboard": True,
             "description": "A control with enough words to take some room"}
            for index in range(controls)],
    }


class CompactJsonTests(unittest.TestCase):
    def test_keeps_meaning_and_order(self):
        text = '{\n  "b": [1, 2.5, "é"],\n  "a": {"z": null, "y": true}\n}\n'
        compact = udp_datagram.compact_json(text)
        self.assertEqual(compact, '{"b":[1,2.5,"é"],"a":{"z":null,"y":true}}')
        self.assertEqual(list(json.loads(compact)), ["b", "a"])

    def test_passes_non_json_through(self):
        self.assertEqual(udp_datagram.compact_json("not json {"), "not json {")


    def test_lone_surrogate_falls_back_to_the_original_text(self):
        text = '{"a": "\\ud800"}'
        self.assertEqual(udp_datagram.compact_json(text), text)


class SendLimitMessageTests(unittest.TestCase):
    def test_broadcast_over_the_mtu_does_not_blame_the_host_limit(self):
        with mock.patch.object(udp_datagram, "send_limit", return_value=MAC_LIMIT):
            with self.assertRaises(udp_datagram.DatagramTooLong) as caught:
                udp_datagram.sendto(CappedSocket(limit=1472), b"x" * 2000,
                                    ("255.255.255.255", 9), "/all/e/points")
        message = str(caught.exception)
        self.assertIn("/all/e/points is 2,000 bytes", message)
        self.assertIn("broadcast", message)
        self.assertNotIn("send limit", message)
        self.assertEqual(caught.exception.errno, errno.EMSGSIZE)

    def test_send_limit_is_read_once(self):
        udp_datagram.send_limit.cache_clear()
        self.addCleanup(udp_datagram.send_limit.cache_clear)
        with mock.patch.object(udp_datagram.subprocess, "run") as run, \
                mock.patch.object(udp_datagram.sys, "platform", "darwin"):
            run.return_value = mock.Mock(stdout="9216\n")
            self.assertEqual(udp_datagram.send_limit(), 9216)
            self.assertEqual(udp_datagram.send_limit(), 9216)
        self.assertEqual(run.call_count, 1)

    def test_real_send_past_the_ipv4_limit_names_size_and_limit(self):
        # Over 65,535 bytes no host can send it, so this runs a real socket.
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        packet = b"x" * 70000
        with self.assertRaises(udp_datagram.DatagramTooLong) as caught:
            udp_datagram.sendto(sock, packet, ("127.0.0.1", 9), "/os/params reply")
        message = str(caught.exception)
        self.assertIn("/os/params reply is 70,000 bytes", message)
        self.assertIn("UDP send limit", message)
        self.assertNotIn("Errno", message)
        self.assertEqual(caught.exception.errno, errno.EMSGSIZE)

    def test_other_errors_pass_through(self):
        sock = mock.Mock()
        sock.sendto.side_effect = OSError(errno.EHOSTUNREACH, "No route to host")
        with self.assertRaises(OSError) as caught:
            udp_datagram.sendto(sock, b"x", ("127.0.0.1", 9), "x")
        self.assertNotIsInstance(caught.exception, udp_datagram.DatagramTooLong)


class AuditionParamsReplyTests(unittest.TestCase):
    def rig(self, document):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        patch = Path(directory.name) / "big"
        patch.mkdir()
        (patch / "main.pd").write_text("#N canvas 0 0 100 100 10;\n")
        path = patch / "bopos.patch.json"
        path.write_text(json.dumps(document, indent=2) + "\n")
        rig = object.__new__(audition.AuditionRig)
        rig.nodes = [audition.VirtualNode(0, 1, "audition-0001", 16661)]
        rig.args = mock.Mock(manifest=str(path), target="127.0.0.1", report_port=5550)
        rig.sock = CappedSocket()
        return rig, path

    def ask_params(self, rig):
        rig.relay(audition.osc_datagram("/1/os/params"), ("127.0.0.1", 4000))

    def test_indented_manifest_over_mac_limit_goes_through(self):
        document = manifest(60)
        rig, path = self.rig(document)
        self.assertGreater(path.stat().st_size, MAC_LIMIT)
        self.ask_params(rig)
        self.assertEqual(len(rig.sock.sent), 1)
        packet, destination = rig.sock.sent[0]
        self.assertEqual(destination, ("127.0.0.1", 5550))
        reply = osc_message.OscMessage(packet)
        self.assertEqual(reply.address, "/os/params")
        self.assertEqual(json.loads(reply.params[0]), document)

    def test_manifest_too_big_even_compact_fails_clearly(self):
        rig, _path = self.rig(manifest(120))
        # audition imports the module from python/ on its own path.
        module = audition.udp_datagram
        with mock.patch.object(module, "send_limit", return_value=MAC_LIMIT):
            with self.assertRaises(module.DatagramTooLong) as caught:
                self.ask_params(rig)
        message = str(caught.exception)
        self.assertRegex(message, r"^/os/params reply \(the patch manifest\) is "
                                  r"\d{2},\d{3} bytes, over this host's UDP send "
                                  r"limit of 9,216 bytes")
        self.assertEqual(rig.sock.sent, [])


class SimfleetParamsReplyTests(unittest.TestCase):
    def test_params_reply_is_compact(self):
        from tools import simfleet
        fleet = object.__new__(simfleet.SimFleet)
        fleet.args = mock.Mock(report_port=5550, state_dir=None, drop=0)
        device = simfleet.Device("0001", "0001", 0, "probe", wired=True,
                                 ephemeral=True, release="1.0.0")
        device.state = "running"
        fleet.devices = [device]
        fleet.sock = CappedSocket()
        fleet.protocol = simfleet.ContractProtocol()
        fleet.log = mock.Mock()
        document = manifest(60)
        fleet.manifest_text = json.dumps(document, indent=2)
        self.assertGreater(len(fleet.manifest_text), MAC_LIMIT)
        fleet.receive_contract(audition.osc_datagram("/all/os/params"),
                               ("127.0.0.1", 4000))
        self.assertEqual(len(fleet.sock.sent), 1)
        reply = osc_message.OscMessage(fleet.sock.sent[0][0])
        self.assertEqual(json.loads(reply.params[0]), document)


class DashboardSendTests(unittest.TestCase):
    def test_too_long_send_reports_size_not_errno_text(self):
        sys.path.insert(0, str(REPO / "dashboard"))
        from types import SimpleNamespace
        import osc_bridge
        state = SimpleNamespace(devices={}, data={}, save_debounced=mock.Mock())
        broadcast = mock.Mock()
        bridge = osc_bridge.OSCBridge(state, broadcast, 0, 0, "127.0.0.1")
        self.addCleanup(bridge.close)
        bridge._sender_for = lambda destination: CappedSocket()
        with mock.patch.object(udp_datagram, "send_limit", return_value=MAC_LIMIT):
            sent = bridge._send_to("/1/os/io-write", ["x" * 10000],
                                   ("127.0.0.1", 6660), "test")
        self.assertFalse(sent)
        kind, payload = broadcast.call_args.args
        self.assertEqual(kind, "osc_transport_error")
        self.assertEqual(payload["errno"], errno.EMSGSIZE)
        self.assertRegex(payload["message"], r"^/1/os/io-write is 10,\d{3} bytes, "
                                             r"over this host's UDP send limit of 9,216")


if __name__ == "__main__":
    unittest.main()
