"""Declared outside OSC input, runtime routing and deterministic fades."""
import asyncio
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dashboard'))
from osc_input import translate, reference, MasterRamp, OSCInput, InputProtocol
from osc_bridge import OSCBridge
from state import InstallationState
from pythonosc.osc_message_builder import OscMessageBuilder


MANIFEST = {'events': [
    {'name': 'hit', 'fields': [
        {'name': 'gain', 'kind': 'float', 'min': 0, 'max': 1},
        {'name': 'mode', 'kind': 'enum', 'min': 0, 'max': 2, 'optional': True, 'default': 1},
        {'name': 'file', 'kind': 'text', 'optional': True, 'default': 'folder/file'}]},
    {'name': 'same', 'fields': []},
    {'path': ['os'], 'name': 'play', 'fields': []}],
    'params': [{'name': 'gain', 'kind': 'float'}, {'name': 'same', 'kind': 'float'}]}
GROUPS = {'3': {'id': 3, 'name': 'spot1'}}


class TranslationTests(unittest.TestCase):
    def trans(self, address, args=(), lead=500):
        result, error = translate(address, args, MANIFEST, GROUPS, 123000000, lead)
        self.assertIsNone(error)
        return result

    def reject(self, address, args=()):
        result, reason = translate(address, args, MANIFEST, GROUPS, 0, 500)
        self.assertIsNone(result)
        self.assertTrue(reason)

    def test_targets_defaults_and_stamp(self):
        for target, selector in [('all', 'all'), ('12', '12'), ('0012', '12'), ('g3', 'g3'), ('spot1', 'g3')]:
            result = self.trans('/' + target + '/hit', [.5])
            self.assertEqual(result.address, '/' + selector + '/e/hit')
            self.assertEqual(result.args, ['623000000', .5, 1, 'folder/file'])
        self.assertEqual(self.trans('/all/e/hit', [1], lead=0).args[0], '0')

    def test_clamps_and_numeric_coercion(self):
        result = self.trans('/all/hit', [4, 8.0, 'file'])
        self.assertEqual(result.args[1:], [1.0, 2, 'file'])
        self.assertIsInstance(result.args[1], float)
        self.assertIsInstance(result.args[2], int)
        self.assertEqual(len(result.clamps), 2)
        self.assertEqual(self.trans('/all/hit', [-4, -8]).args[1:3], [0., 0])

    def test_rejection_and_ambiguity(self):
        for address, args in [('/all/hit', []), ('/all/hit', [1, .5]),
                              ('/all/hit', ['1']), ('/all/hit', [1, 1, 4]),
                              ('/all/hit', [1, 1, 'has space']),
                              ('/all/hit', [float('nan')]), ('/all/hit', [1,1,'x',3]),
                              ('/all/same', []), ('/all/os/play', []),
                              ('/all/e/gain', []), ('/all/p/hit', []),
                              ('/all/e/unknown', []), ('/unknown/hit', [1]),
                              ('/g99/hit', [1]), ('/2147483648/hit', [1]), ('/all//hit', [1])]:
            with self.subTest(address=address, args=args):
                self.reject(address, args)
        self.trans('/all/e/same')
        self.trans('/all/e/os/play')
        self.assertEqual(self.trans('/spot1/p/same', [1, '2s']).args, [1, '2s'])

    def test_commands_and_points(self):
        for address, forwarded in [('/pt', '/pt'), ('/point', '/pt'), ('/pt/clear', '/pt/clear'),
                                   ('/point/clear', '/pt/clear')]:
            result = self.trans(address, [1, 2])
            self.assertEqual((result.args, result.address), ([1, 2], forwarded))
        for duration, ms in [(50, 50), ('250ms', 250), ('10s', 10000), ('1.5m', 90000)]:
            self.assertEqual(self.trans('/bop/master', [.5, duration]).args, [.5, ms])
        for address, args in [('/bop/master', [2]), ('/bop/master', [.5, -1]),
                              ('/bop/mute', [2]), ('/bop/lead', [1.5]),
                              ('/bop/lead', [10001]), ('/bop/patch', ['x'])]:
            self.reject(address, args)


class RuntimeTests(unittest.TestCase):
    def app(self):
        app = Mock()
        app.supervisor_mode = 'live'
        app.state.data = {'master': 1., 'groups': GROUPS, 'editor': {'params': {}}}
        app.live_control_manifest.return_value = MANIFEST
        app.osc._selector_seats.return_value = [{'id': 0, 'params': {}}]
        return app

    def test_state_bursts_coalesce_with_a_trailing_flush(self):
        for address, args in [('/all/missing', []), ('/all/gain', [.5])]:
            with self.subTest(address=address):
                now, scheduled = [0.], []
                def schedule(delay, callback):
                    handle = Mock()
                    scheduled.append((delay, callback, handle))
                    return handle
                app = self.app()
                receiver = OSCInput(app, clock=lambda: now[0], schedule=schedule)
                published = []
                app.queue_broadcast.side_effect = lambda *_: published.append(
                    receiver.recent[-1]['address'] if not args
                    else app.osc._store_fade_destination.call_args.args[2])
                for index in range(60):
                    receiver.handle(address + str(index) if not args else address,
                                    [index / 100] if args else [], 'ip')
                self.assertEqual(app.queue_broadcast.call_args_list,
                                 [unittest.mock.call('state')])
                self.assertEqual(len(scheduled), 1)
                self.assertEqual(scheduled[0][0], .1)
                self.assertEqual(app.osc.send.call_count,
                                 60 if address == '/all/gain' else 0)
                now[0] = .1
                scheduled[0][1]()
                self.assertEqual(app.queue_broadcast.call_args_list,
                                 [unittest.mock.call('state')] * 2)
                self.assertEqual(published[-1], .59 if args else '/all/missing59')
                self.assertIsNone(receiver._state_flush)
                # An idle window produces no further publications. Another
                # burst inside this window shares one newly scheduled flush.
                for _ in range(60):
                    receiver.handle(address, args, 'ip')
                self.assertEqual(app.queue_broadcast.call_count, 2)
                self.assertEqual(len(scheduled), 2)
                now[0] = .2
                scheduled[1][1]()
                self.assertEqual(app.queue_broadcast.call_count, 3)
                receiver.handle(address, args, 'ip')
                receiver.close()
                scheduled[-1][2].cancel.assert_called_once()

    def test_ring_and_forwarding(self):
        app = self.app()
        receiver = OSCInput(app, schedule=Mock())
        for _ in range(60):
            receiver.handle('/all/missing', [], '1.2.3.4')
        self.assertEqual(len(receiver.snapshot()['recent']), 50)
        receiver.handle('/spot1/hit', [3], '1.2.3.4')
        self.assertEqual(receiver.recent[-1]['kind'], 'clamp')
        sent = app.osc.send.call_args.args
        self.assertEqual(sent[0], '/g3/e/hit')
        self.assertGreater(int(sent[1][0]), 0)
        receiver.handle('/all/gain', [.75], 'ip')
        app.osc._store_fade_destination.assert_called_with(
            app.osc._selector_seats.return_value, 'gain', .75)
        receiver.handle('/pt', [0], 'ip')
        self.assertEqual(app.osc.send.call_args.kwargs, {'source': 'input', 'sender': 'ip'})
        receiver.handle('/bop/mute', [1], 'ip')
        self.assertTrue(app.state.data['muted'])
        receiver.handle('/bop/lead', [123], 'ip')
        self.assertEqual(app.state.data['event_lead_ms'], 123)

    def test_editor_manifest_and_mirror(self):
        app = self.app()
        app.supervisor_mode = 'edit'
        app.state.data['editor']['patch'] = 'edited'
        app.editor_target.return_value = {'params': {}, 'groups': []}
        receiver = OSCInput(app, schedule=Mock())
        receiver.handle('/all/gain', [.5], 'ip')
        app.live_control_manifest.assert_called_with('edited')
        app.osc._store_fade_destination.assert_called_with(
            [app.editor_target.return_value], 'gain', .5)

    def test_editor_mirror_obeys_the_forwarded_selector(self):
        app = self.app()
        app.supervisor_mode = 'edit'
        app.state.data['editor']['patch'] = 'edited'
        app.editor_target.return_value = {'params': {}, 'groups': []}
        receiver = OSCInput(app, schedule=Mock())
        receiver.handle('/12/gain', [.5], 'ip')
        app.osc._store_fade_destination.assert_called_with([], 'gain', .5)
        app.osc.send.assert_called_with('/12/p/gain', [.5])

    def test_real_bridge_records_scalar_and_automation(self):
        app = self.app()
        seats = {'0': {'id': 0, 'groups': [3], 'params': {}, 'bound': 'node'}}
        devices = {'node': {'uid': 'node', 'params': {}}}
        app.state = SimpleNamespace(data={'groups': GROUPS}, seats=seats,
                                    devices=devices, save_debounced=Mock(),
                                    clean_group_id=InstallationState.clean_group_id)
        app.osc = OSCBridge(app.state, Mock(), 0, 0, '127.0.0.1')
        app.osc.send = Mock()
        receiver = OSCInput(app, schedule=Mock())
        receiver.handle('/spot1/gain', [.75], 'ip')
        self.assertEqual(seats['0']['params']['gain'], .75)
        self.assertEqual(devices['node']['params']['gain'], .75)
        app.osc.send.assert_called_with('/g3/p/gain', [.75])
        receiver.handle('/all/p/gain', [.2, '2s'], 'ip')
        self.assertEqual(app.osc.automation['0']['gain']['kind'], 'fade')
        self.assertEqual(seats['0']['params']['gain'], .2)
        app.osc.send.assert_called_with('/all/p/gain', [.2, '2s'])
        # Parameter arguments still pass through without storing invalid scalars.
        receiver.handle('/all/p/gain', [b'blob'], 'ip')
        app.osc.send.assert_called_with('/all/p/gain', [b'blob'])
        self.assertEqual(seats['0']['params']['gain'], .2)

    def test_packet_and_invalid_datagram(self):
        receiver = Mock()
        protocol = InputProtocol(receiver)
        protocol.datagram_received(b'broken', ('ip', 12))
        receiver.note.assert_called_once()
        message = OscMessageBuilder(address='/bop/lead')
        message.add_arg(12)
        protocol.datagram_received(message.build().dgram, ('ip', 12))
        receiver.handle.assert_called_once_with('/bop/lead', [12], 'ip')

    def test_input_is_tapped_with_outcomes_and_forwards_point_as_pt(self):
        app = self.app()
        receiver = OSCInput(app, schedule=Mock())
        receiver.handle('/point', [1, 0, 1., 2., 3., 1], '192.0.2.4')
        receiver.handle('/point', ['bad'], '192.0.2.4')
        receiver.handle('/pt/clear', [3], '192.0.2.4')
        receiver.handle('/nope/x', [], '192.0.2.4')
        taps = [call.args for call in app.monitor_transport.tap.call_args_list]
        self.assertEqual([t[1] for t in taps], ['/point', '/point', '/pt/clear', '/nope/x'])
        self.assertTrue(all(call.kwargs['origin'] == 'input' for call in app.monitor_transport.tap.call_args_list))
        outcomes = [call.kwargs['outcome'] for call in app.monitor_transport.tap.call_args_list]
        self.assertEqual(outcomes[0], {'kind': 'accepted', 'address': '/pt'})
        self.assertEqual(outcomes[1]['note'], 'not a point frame; sent on unchanged')
        self.assertEqual(outcomes[2], {'kind': 'accepted'})
        self.assertEqual(outcomes[3]['kind'], 'rejected')
        sent = [call.args[0] for call in app.osc.send.call_args_list]
        self.assertEqual(sent, ['/pt', '/pt', '/pt/clear'])

    def test_a_failing_monitor_tap_never_gates_handling(self):
        app = self.app()
        app.monitor_transport.tap.side_effect = ValueError('tap broke')
        receiver = OSCInput(app, schedule=Mock())
        with self.assertLogs('osc_input', 'ERROR'):
            receiver.handle('/point', [0, 1., 2., 3., 1], '192.0.2.4')
        self.assertEqual([call.args[0] for call in app.osc.send.call_args_list], ['/pt'])
        self.assertEqual(receiver.snapshot()['recent'], [])        # not turned into a rejection

    def test_clamp_outcome_and_non_osc_packet_are_tapped(self):
        app = self.app()
        receiver = OSCInput(app, schedule=Mock())
        receiver.handle('/all/e/hit', [99], '192.0.2.4')
        outcome = app.monitor_transport.tap.call_args.kwargs['outcome']
        self.assertEqual(outcome['kind'], 'clamped')
        self.assertTrue(outcome['clamps'])
        InputProtocol(receiver).datagram_received(b'broken', ('192.0.2.9', 12))
        args = app.monitor_transport.tap.call_args
        self.assertEqual(args.args, ('in', '', [], '192.0.2.9'))
        self.assertEqual(args.kwargs['outcome'], {'kind': 'rejected', 'reason': 'invalid OSC packet'})

    def test_stop_records_the_stopped_value_before_the_automation_is_dropped(self):
        app = self.app()
        order = Mock()
        app.store_stopped_automation = order.store
        app.osc.record_param_for = order.record
        receiver = OSCInput(app, schedule=Mock())
        receiver.handle('/all/p/gain', ['stop'], 'ip')
        self.assertEqual([call[0] for call in order.mock_calls], ['store', 'record'])
        seats, declaration = order.store.call_args.args
        self.assertEqual((seats, declaration['identity'], declaration['kind']),
                         (app.osc._selector_seats.return_value, 'gain', 'float'))
        app.osc.send.assert_called_with('/all/p/gain', ['stop'])
        order.reset_mock()
        receiver.handle('/all/p/gain', [.5], 'ip')  # an ordinary value is not a stop
        order.store.assert_not_called()

    def test_a_stop_that_cannot_be_saved_sends_nothing(self):
        app = self.app()
        app.store_stopped_automation = Mock(side_effect=OSError('disk full'))
        receiver = OSCInput(app, schedule=Mock())
        receiver.handle('/all/p/gain', ['stop'], 'ip')
        app.osc.send.assert_not_called()
        app.osc.record_param_for.assert_not_called()
        self.assertIn('no command was sent', receiver.recent[-1]['reason'])

    def test_reference_carries_descriptions_and_a_text_default(self):
        manifest = {'controls': [
            {'name': 'gain', 'kind': 'float', 'description': 'Output level'},
            {'name': 'label', 'kind': 'text', 'default': 'hello'},
            {'name': 'plain', 'kind': 'float'},
            {'name': 'snap', 'kind': 'event', 'fields': [
                {'name': 'amount', 'kind': 'float', 'description': 'How hard'},
                {'name': 'plain', 'kind': 'text'}], 'description': 'A click'}]}
        ref = reference(manifest, {})
        by_name = {item['name']: item for item in ref['params'] + ref['events']}
        self.assertEqual(by_name['gain']['description'], 'Output level')
        self.assertEqual(by_name['snap']['description'], 'A click')
        self.assertNotIn('description', by_name['plain'])
        self.assertEqual(by_name['snap']['fields'][0]['description'], 'How hard')
        self.assertNotIn('description', by_name['snap']['fields'][1])
        self.assertEqual(by_name['label']['default'], 'hello')

    def test_reference_lists_the_points_card(self):
        points = OSCInput(self.app()).snapshot()['reference']['points']
        self.assertEqual([(p['address'], p['args']) for p in points],
                         [('/point', '<n> <id x y r f>×n'), ('/point', '<id> <x> <y> <r> <f>'),
                          ('/point/clear', '<id>')])

    def test_ramp_steps_cancellation_and_persistence(self):
        now, queue, values = [0.], [], []
        def schedule(delay, callback):
            handle = Mock()
            queue.append((callback, handle))
            return handle
        ramp = MasterRamp(values.append, lambda: now[0], schedule)
        ramp.start(1, 0, 1000)
        self.assertEqual(values, [1])
        now[0] = .5
        callback, _ = queue.pop()
        callback()
        self.assertEqual(values[-1], .5)
        pending = queue[-1][1]
        ramp.start(.5, .8, 0)
        pending.cancel.assert_called_once()
        self.assertAlmostEqual(values[-1], .8)
        with tempfile.TemporaryDirectory() as directory:
            state = InstallationState(directory, None)
            app = self.app()
            app.state = state
            receiver = OSCInput(app, schedule=Mock())
            receiver.ramp = MasterRamp(receiver.emit_master, lambda: now[0], schedule)
            receiver.set_master(.2, 1000)
            self.assertEqual(state.data['master'], 1.)
            self.assertEqual(state.durable()['master'], .2)
            # Another save mid-fade must keep the destination.
            state.save()
            self.assertEqual(InstallationState(directory, None).data['master'], .2)
            async def immediate():
                receiver.set_master(.7)
                await state.close()
            asyncio.run(immediate())
            self.assertAlmostEqual(state.data['master'], .7)
            self.assertEqual(state.durable()['master'], .7)


if __name__ == '__main__':
    unittest.main()
