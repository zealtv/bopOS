"""Sent point observations, caller attribution and visual-rate delivery."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dashboard'))
from osc_bridge import OSCBridge
from osc_input import OSCInput
from show_engine import ShowEngine
from monitor_transport import MonitorTransport


def bridge():
    state = SimpleNamespace(data={'points': {}}, devices={})
    result = OSCBridge(state, Mock(), 0, 0, '127.0.0.1', stream_port=0)
    result._send_to = Mock(return_value=True)
    return result


class ObservedPointTests(unittest.TestCase):
    def setUp(self):
        self.bridge = bridge()

    def snapshot(self):
        return self.bridge.observed_points.snapshot()

    def test_full_frame_replaces_and_empty_frame_clears(self):
        self.bridge.send('/pt', [2, 0, 1., 2., 3., 1, 7, 4., 5., 6., 2])
        self.assertEqual(set(self.snapshot()['points']), {'0', '7'})
        self.bridge.send('/pt', [1, 8, 0., 0., 1., 0])
        self.assertEqual(set(self.snapshot()['points']), {'8'})
        self.bridge.send('/pt', [0])
        self.assertEqual(self.snapshot()['points'], {})

    def test_sparse_upserts_and_clear_removes_only_one(self):
        self.bridge.send('/pt', [0, 1., 2., 3., 1])
        self.bridge.send('/pt', [9, 4., 5., 6., 2])
        self.bridge.send('/pt', [0, 7., 8., 9., 0])
        row = self.snapshot()['points']['0']
        self.assertEqual([row[k] for k in ('id', 'x', 'y', 'r', 'falloff')],
                         [0, 7., 8., 9., 0])
        self.bridge.send('/pt/clear', [0])
        self.assertEqual(set(self.snapshot()['points']), {'9'})
        saved = self.snapshot()
        self.bridge.send('/pt/clear', [9])
        self.assertEqual(set(saved['points']), {'9'})  # retained snapshots stay whole

    def test_malformed_is_counted_atomic_and_still_forwarded(self):
        self.bridge.send('/pt', [0, 1., 2., 3., 1])
        original = self.snapshot()['points']
        malformed = [('/pt', []), ('/pt', [2, 0, 1., 2., 3., 1]),
                     ('/pt', [1, 8, 'bad', 0., 1., 1]),
                     ('/pt', [0, float('inf'), 0., 1., 1]),
                     ('/pt/clear', [0, 1]), ('/pt', [-1])]
        for address, args in malformed:
            self.bridge.send(address, args)
            self.bridge._send_to.assert_called_with(address, args, self.bridge.destination, 'execution')
            self.assertEqual(self.snapshot()['points'], original)
        self.assertEqual(self.snapshot()['ignored'], len(malformed))
        self.bridge.send('/all/p/gain', [.5])
        self.assertEqual(self.snapshot()['ignored'], len(malformed))

    def test_seats_motion_catchup_and_editor_are_attributed_separately(self):
        point = {'id': 0, 'x': 5., 'y': 4., 'r': 3., 'falloff': 1}
        with patch('osc_bridge.time.time', return_value=123.):
            self.bridge.upsert_point(dict(point))
            self.bridge.send_points_frame()
            self.bridge.send_editor_point(dict(point, x=-2.))
        snapshot = self.snapshot()
        self.assertEqual(snapshot['points']['0']['source'], 'seats')
        self.assertEqual(snapshot['points']['0']['sent_at'], 123.)
        self.assertEqual(snapshot['editor_points']['0']['source'], 'editor')
        self.assertEqual(snapshot['editor_points']['0']['x'], -2.)
        self.bridge.clear_editor_point(0)
        self.assertEqual(self.snapshot()['editor_points'], {})
        self.assertIn('0', self.snapshot()['points'])
        self.bridge.clear_point(0)
        self.assertEqual(self.snapshot()['points'], {})

    def test_outside_input_records_sender_without_mutating_authored_points(self):
        app = SimpleNamespace(osc=self.bridge, state=self.bridge.state,
                              supervisor_mode='live', live_control_manifest=lambda _patch=None: {})
        receiver = OSCInput(app, schedule=Mock())
        receiver.handle('/point', [0, 1., 2., 3., 1], '192.0.2.4')
        row = self.snapshot()['points']['0']
        self.assertEqual((row['source'], row['sender']), ('input', '192.0.2.4'))
        self.assertEqual(self.bridge.state.data['points'], {})
        receiver.handle('/pt', ['bad'], '192.0.2.4')
        self.assertEqual(self.snapshot()['ignored'], 1)

    def test_point_long_name_is_not_a_point_the_fleet_holds(self):
        # Nodes route only /pt; only the input port rewrites /point.
        self.bridge.send('/point', [0, 1., 2., 3., 1], source='monitor')
        ShowEngine(self.bridge, AsyncMock())._send_message(
            {'address': '/point', 'target': ['all'],
             'args': [{'value': v} for v in [0, 1., 2., 3., 1]]})
        snap = self.snapshot()
        self.assertEqual((snap['points'], snap['driver'], snap['ignored']), ({}, None, 0))

    def test_show_attribution(self):
        engine = ShowEngine(self.bridge, AsyncMock())
        engine._send_message({'address': '/pt', 'target': ['all'],
                             'args': [{'value': v} for v in [0, 1., 2., 3., 1]]})
        self.assertEqual(self.snapshot()['points']['0']['source'], 'show')
        self.assertIsNone(self.snapshot()['points']['0']['sender'])

    def test_failed_send_does_not_claim_points_were_sent(self):
        self.bridge._send_to.return_value = False
        self.bridge.send('/pt', [0, 1., 2., 3., 1])
        self.assertEqual(self.snapshot()['points'], {})
        self.assertIsNone(self.snapshot()['last_message'])


class ObservedPointDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_tick_coalesces_with_trailing_update_and_then_silence(self):
        osc = bridge()
        app = SimpleNamespace(osc=osc)
        broker = MonitorTransport(app)
        client = Mock()
        broker.clients.add(client)
        ticks = []

        async def tick(delay):
            self.assertGreaterEqual(delay, 1 / 15)
            ticks.append(delay)
            if len(ticks) > 13:
                raise asyncio.CancelledError
            # 40 Hz input; the final message must appear at the next tick.
            if len(ticks) <= 10:
                for value in range(4):
                    osc.send('/pt', [0, float(len(ticks) * 4 + value), 0., 1., 1])

        with patch('monitor_transport.asyncio.sleep', tick):
            with self.assertRaises(asyncio.CancelledError):
                await broker.run()
        messages = [call.args[0] for call in client.send_core.call_args_list]
        self.assertEqual(len(messages), 10)
        self.assertTrue(all(m['type'] == 'observed_points' for m in messages))
        self.assertEqual(messages[-1]['data']['points']['0']['x'], 43.)

    async def test_connect_sends_current_snapshot(self):
        from server import Dashboard
        from starlette.websockets import WebSocketDisconnect
        osc = bridge()
        osc.send('/pt', [0, 1., 2., 3., 1])
        client = Mock(closed=False)
        client.send_json = AsyncMock()
        client.dispose = AsyncMock()
        socket = Mock()
        socket.accept = AsyncMock()
        socket.receive_json = AsyncMock(side_effect=WebSocketDisconnect())
        app = Mock()
        app.osc = osc
        app.clients = set()
        app.state = osc.state
        app.wifi_confirmations = {}
        app.editor_input.owner = None
        app.monitor_transport.attach.return_value = client
        app.public_state = AsyncMock(return_value={})
        app.catalog = AsyncMock(return_value={})
        await Dashboard.websocket(app, socket)
        snapshots = [c.args[0] for c in client.send_json.call_args_list
                     if c.args[0]['type'] == 'observed_points']
        self.assertEqual(snapshots, [{'type': 'observed_points', 'data': osc.observed_points.snapshot()}])
