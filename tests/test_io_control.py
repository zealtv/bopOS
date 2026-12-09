"""IO control attribution, payloads, inventory and dashboard/simfleet parity."""
import asyncio
import copy
import errno
import json
from pathlib import Path
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'python'), str(ROOT / 'dashboard'),
               str(ROOT / 'tools')]
from io_control import IOControl, BRIDGE_REPLY_TIMEOUT_SECONDS
import io_protocol
from pythonosc.osc_message import OscMessage
from server import Dashboard
import osc_bridge
import simfleet
import test_io_bridge


def facts(scanned=False):
    return {'bus': 1, 'scanned': scanned,
            'addresses': [{'address': '0x48', 'claimed': False},
                          {'address': '0x1a', 'claimed': True}] if scanned else [],
            'modules': {'adc': {'type': 'ads1115', 'address': '0x48',
                                'state': 'running', 'error': None}}}


def write(name='adc', command='threshold'):
    return {'name': name, 'command': command, 'args': [1, 2]}


class ReplySocket:
    def __init__(self):
        self.calls = []

    def sendto(self, data, target):
        message = OscMessage(data)
        self.calls.append((message.address, list(message.params), target))


class PayloadTests(unittest.TestCase):
    def test_rejects_entire_malformed_write_before_osc_encoding(self):
        bad = [None, [], {}, dict(write(), extra=1), dict(write(), name='bridge'),
               dict(write(), name='adc/clear'), dict(write(), command=''),
               dict(write(), args=None)]
        bad.extend(dict(write(), args=[value]) for value in (
            None, {}, [], True, 2**31, float('nan'), float('inf'), 1e100, '\ud800'))
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                io_protocol.validate_write(value)
        self.assertEqual(io_protocol.validate_write(write()), write())

    def test_inventory_copies_and_orders_addresses(self):
        source = facts(True)
        observed = io_protocol.validate_io(source)
        self.assertEqual([r['address'] for r in observed['addresses']], ['0x1a', '0x48'])
        observed['modules']['adc']['state'] = 'errored'
        self.assertEqual(source['modules']['adc']['state'], 'running')
        for source in (dict(facts(), bus=True), dict(facts(), scanned=1),
                       dict(facts(), addresses=[{'address': '0xAA', 'claimed': False}])):
            with self.assertRaises(ValueError):
                io_protocol.validate_io(source)


class AnnouncementTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.timers = []
        self.announced = []
        clock_patch = patch('io_control.time', create=True)
        clock = clock_patch.start()
        self.addCleanup(clock_patch.stop)
        clock.monotonic.side_effect = lambda: self.now

        class Timer:
            def __init__(timer, interval, callback, args=()):
                timer.due = self.now + interval
                timer.callback, timer.args = callback, args
                timer.cancelled = timer.started = False
                self.timers.append(timer)

            def start(timer):
                timer.started = True

            def cancel(timer):
                timer.cancelled = True

            def fire(timer):
                timer.callback(*timer.args)

        self.control = IOControl('node-a', Mock(), Mock(), timer_factory=Timer,
                                 announce=lambda io: self.announced.append((self.now, io)))
        self.addCleanup(self.control.close)

    def advance(self, until):
        while True:
            due = [timer for timer in self.timers
                   if timer.started and not timer.cancelled and timer.due <= until]
            if not due:
                break
            timer = min(due, key=lambda timer: timer.due)
            self.now = timer.due
            timer.started = False
            timer.fire()
        self.now = until

    def registry(self, state):
        observed = facts()
        observed['modules']['adc']['state'] = state
        self.control.handle('/io/registry', [json.dumps(observed)])
        return observed

    def test_one_hundred_flips_in_ten_seconds_keep_the_final_registry(self):
        for index in range(100):
            self.advance(index / 10)
            final = self.registry('running' if index % 2 == 0 else 'errored')
            self.assertEqual(self.control.snapshot(), final)
        self.advance(10)
        self.assertEqual([when for when, _ in self.announced], list(range(11)))
        self.assertEqual(self.announced[-1][1], final)
        self.assertFalse(any(timer.started and not timer.cancelled for timer in self.timers))

    def test_burst_uses_one_timer_and_sends_latest_without_another_update(self):
        first = self.registry('running')
        self.advance(0.1)
        self.registry('errored')
        self.advance(0.2)
        final = self.registry('missing')
        self.assertEqual(self.announced, [(0.0, first)])
        self.assertEqual(len(self.timers), 1)
        self.assertTrue(self.timers[0].started and self.timers[0].daemon)
        self.assertEqual(self.control.snapshot(), final)
        self.advance(1)
        self.assertEqual(self.announced, [(0.0, first), (1.0, final)])
        self.announced[-1][1]['modules'].clear()
        self.assertEqual(self.control.snapshot(), final)

    def test_close_cancels_pending_announcement_even_if_callback_has_started(self):
        self.registry('running')
        self.advance(0.1)
        self.registry('errored')
        self.assertEqual(len(self.timers), 1)
        timer = self.timers[0]
        self.control.close()
        self.assertTrue(timer.cancelled)
        timer.fire()  # model a cancelled callback already waiting on the lock
        self.advance(2)
        self.registry('missing')
        self.assertEqual(len(self.announced), 1)
        self.assertEqual(len(self.timers), 1)


class NodeControlTests(unittest.TestCase):
    def setUp(self):
        self.send = Mock()
        self.errors = Mock()
        self.timers = []
        class Timer:
            def __init__(timer, interval, callback, args):
                timer.interval, timer.callback, timer.args = interval, callback, args
                timer.cancelled = False
                timer.started = False
                self.timers.append(timer)
            def start(timer):
                timer.started = True
            def cancel(timer):
                timer.cancelled = True
            def fire(timer):
                timer.callback(*timer.args)
        self.control = IOControl('node-a', self.send, self.errors, timer_factory=Timer)
        self.addCleanup(self.control.close)
        self.reply = ReplySocket()

    def test_missing_scan_and_write_receipts_expire_silently_and_serve_next(self):
        for kind in ('scan', 'write'):
            with self.subTest(kind=kind):
                raw = json.dumps(write()) if kind == 'write' else None
                for host in ('192.0.2.1', '192.0.2.2'):
                    self.control.request(kind, raw, self.reply, host)
                expired = self.timers[-1]
                self.assertEqual(expired.interval, 3.0)
                self.assertEqual(expired.interval, BRIDGE_REPLY_TIMEOUT_SECONDS)
                self.assertTrue(expired.started and expired.daemon)
                before = self.send.call_count
                expired.fire()
                self.assertEqual(self.send.call_count, before + 1)
                self.assertEqual(len(self.control.pending[kind]), 1)
                self.assertFalse(self.reply.calls)
                self.errors.assert_not_called()
                expired.fire()  # a late cancelled callback cannot expire the next job
                self.assertEqual(len(self.control.pending[kind]), 1)
                self.timers[-1].fire()
                self.assertFalse(self.control.pending[kind])
                self.assertNotIn(kind, self.control.timeouts)

    def test_receipt_and_shutdown_cancel_timers(self):
        self.control.request('scan', None, self.reply, '192.0.2.1')
        finished = self.timers[-1]
        self.control.handle('/io/scanned', [json.dumps(facts(True))])
        self.assertTrue(finished.cancelled)
        self.control.request('scan', None, self.reply, '192.0.2.2')
        finished.fire()
        self.assertEqual(len(self.control.pending['scan']), 1)
        active = self.timers[-1]
        self.control.close()
        self.assertTrue(active.cancelled)
        active.fire()
        self.assertFalse(self.control.pending['scan'])
        self.assertFalse(self.control.timeouts)

    def test_scan_fifo_does_not_confuse_registry_with_terminal_scan(self):
        for host in ('192.0.2.1', '192.0.2.2'):
            self.control.request('scan', None, self.reply, host)
        self.send.assert_called_once_with('/io/scan', [])
        self.control.handle('/io/registry', [json.dumps(facts())])
        self.assertFalse(self.reply.calls)
        self.control.handle('/io/scanned', [json.dumps(facts(True))])
        self.assertEqual(self.send.call_count, 2)
        self.control.handle('/io/scanned', [json.dumps(io_protocol.empty_io())])
        self.assertEqual([call[2] for call in self.reply.calls],
                         [('192.0.2.1', 5550), ('192.0.2.2', 5550)])
        self.assertTrue(json.loads(self.reply.calls[0][1][1])['scanned'])
        self.assertIsNone(json.loads(self.reply.calls[1][1][1])['bus'])
        self.assertFalse(self.control.pending['scan'])

    def test_write_waits_for_matching_success_or_error_and_queues_fifo(self):
        for payload in (write(), write('lights', 'fill')):
            self.control.request('write', json.dumps(payload), self.reply, '192.0.2.1')
        self.send.assert_called_once_with('/io/adc', ['threshold', 1, 2])
        self.control.handle('/io/written', ['adc', 'other-command'])
        self.control.handle('/io/error', ['other-module', 'write-failed'])
        self.assertFalse(self.reply.calls)
        self.control.handle('/io/written', ['adc', 'threshold'])
        self.send.assert_called_with('/io/lights', ['fill', 1, 2])
        self.control.handle('/io/error', ['lights', 'write-failed'])
        self.assertEqual([call[1][1] for call in self.reply.calls], ['ok', 'err'])
        self.assertEqual(json.loads(self.reply.calls[1][1][2]),
                         {'name': 'lights', 'command': 'fill', 'error': 'write-failed'})
        self.errors.assert_any_call('lights', 'write-failed')
        self.assertFalse(self.control.pending['write'])

    def test_invalid_write_and_invalid_registry_do_not_mutate_or_send(self):
        self.control.request('write', '{', self.reply, '192.0.2.1')
        self.send.assert_not_called()
        self.assertEqual(json.loads(self.reply.calls[0][1][2])['error'], 'invalid-arguments')
        self.control.handle('/io/registry', ['{}'])
        self.assertEqual(self.control.snapshot(), io_protocol.empty_io())

    def test_performance_refuses_write_without_module_fault_and_allows_scan(self):
        self.control.handle('/io/registry', [json.dumps(facts())])
        self.control.write_allowed = lambda: False
        self.control.request('write', json.dumps(write()), self.reply, '192.0.2.1')
        self.send.assert_not_called()
        self.assertEqual(self.reply.calls, [('/os/io-write', ['node-a', 'err',
            json.dumps({'name': 'adc', 'command': 'threshold', 'error': 'performance'})],
            ('192.0.2.1', 5550))])
        self.assertFalse(self.control.pending['write'])
        self.assertFalse(self.timers)
        self.control.handle('/io/error', ['adc', 'performance'])
        self.errors.assert_not_called()
        self.assertEqual(self.control.snapshot(), facts())
        with self.assertRaises(ValueError):
            io_protocol.validate_io(dict(facts(), modules={'adc': dict(
                facts()['modules']['adc'], state='errored', error='performance')}))
        self.control.request('scan', None, self.reply, '192.0.2.1')
        self.send.assert_called_once_with('/io/scan', [])
        self.control.handle('/io/scanned', [json.dumps(facts(True))])
        self.assertEqual(self.reply.calls[-1][0], '/os/io-scan')

    def test_queued_writes_recheck_on_success_error_and_timeout(self):
        for completion in ('success', 'error', 'timeout'):
            with self.subTest(completion=completion):
                self.control.write_allowed = lambda: True
                self.send.reset_mock()
                self.errors.reset_mock()
                self.reply.calls.clear()
                self.control.request('write', json.dumps(write()), self.reply, '192.0.2.1')
                self.control.request('write', json.dumps(write('lights', 'fill')),
                                     self.reply, '192.0.2.2')
                self.control.write_allowed = lambda: False
                if completion == 'success':
                    self.control.handle('/io/written', ['adc', 'threshold'])
                elif completion == 'error':
                    self.control.handle('/io/error', ['adc', 'write-failed'])
                else:
                    self.timers[-1].fire()
                self.send.assert_called_once_with('/io/adc', ['threshold', 1, 2])
                self.assertEqual(json.loads(self.reply.calls[-1][1][2]),
                    {'name': 'lights', 'command': 'fill', 'error': 'performance'})
                self.assertEqual(self.reply.calls[-1][2], ('192.0.2.2', 5550))
                self.assertFalse(self.control.pending['write'])
                self.assertNotIn('write', self.control.timeouts)
                if completion != 'error':
                    self.errors.assert_not_called()

    def test_node_mode_entry_refuses_waiting_writes_and_exit_does_not_replay(self):
        import test_log_config as fixture
        node = fixture.bopos
        with tempfile.TemporaryDirectory() as root:
            state = SimpleNamespace(uid='node-a', performance=False,
                performance_path=str(Path(root) / 'performance.json'), io_control=self.control)
            self.control.write_allowed = lambda: node.development_allowed('io-write', state)
            for name, host in (('adc', '192.0.2.1'), ('lights', '192.0.2.2'),
                               ('other', '192.0.2.3')):
                node.dispatch_uid_admin('io-write', [json.dumps(write(name))],
                                        state, self.reply, host)
            self.control.handle('/io/registry', [json.dumps(facts())])
            with patch.object(node, 'report_reply', return_value=True), \
                    patch.object(node.nodelog, 'change_destination', side_effect=lambda update: update()):
                self.assertTrue(node.set_performance(1, self.reply, '192.0.2.4', state))
                self.assertTrue(state.performance)
                self.assertEqual([json.loads(call[1][2])['name'] for call in self.reply.calls],
                                 ['lights', 'other'])
                self.assertTrue(all(json.loads(call[1][2])['error'] == 'performance'
                                    for call in self.reply.calls))
                self.assertEqual(len(self.control.pending['write']), 1)
                self.assertFalse(self.timers[0].cancelled)
                self.control.handle('/io/written', ['adc', 'threshold'])
                self.assertEqual(self.reply.calls[-1][1][1], 'ok')
                self.assertEqual(self.control.snapshot(), facts())
                self.errors.assert_not_called()
                self.assertTrue(node.set_performance(0, self.reply, '192.0.2.4', state))
                self.send.assert_called_once_with('/io/adc', ['threshold', 1, 2])
                self.assertFalse(self.control.pending['write'])
                node.dispatch_uid_admin('io-write', [json.dumps(write())], state,
                                        self.reply, '192.0.2.1')
                self.assertEqual(self.send.call_count, 2)

    def test_performance_entry_serializes_with_a_bridge_send_in_progress(self):
        import test_log_config as fixture
        node = fixture.bopos
        sending, release, changing, acknowledged = (threading.Event() for _ in range(4))
        def send(address, values):
            sending.set()
            if not release.wait(30):
                raise RuntimeError('fixture bridge send was not released')
        self.send.side_effect = send
        with tempfile.TemporaryDirectory() as root:
            state = SimpleNamespace(uid='node-a', performance=False,
                performance_path=str(Path(root) / 'performance.json'), io_control=self.control)
            self.control.write_allowed = lambda: node.development_allowed('io-write', state)
            def enter():
                changing.set()
                node.set_performance(1, self.reply, '192.0.2.2', state)
            with patch.object(node, 'report_reply', side_effect=lambda *args: acknowledged.set()), \
                    patch.object(node.nodelog, 'change_destination', side_effect=lambda update: update()), \
                    ThreadPoolExecutor(max_workers=2) as workers:
                write_job = workers.submit(node.dispatch_uid_admin, 'io-write',
                    [json.dumps(write())], state, self.reply, '192.0.2.1')
                try:
                    self.assertTrue(sending.wait(30))
                    mode_job = workers.submit(enter)
                    self.assertTrue(changing.wait(30))
                    self.assertFalse(acknowledged.wait(.05))
                    self.assertFalse(state.performance)
                finally:
                    release.set()
                self.assertTrue(write_job.result(timeout=30))
                mode_job.result(timeout=30)
                self.assertTrue(acknowledged.is_set())
                self.assertTrue(state.performance)
                node.dispatch_uid_admin('io-write', [json.dumps(write('lights'))],
                                        state, self.reply, '192.0.2.3')
                self.send.assert_called_once_with('/io/adc', ['threshold', 1, 2])
                self.assertEqual(json.loads(self.reply.calls[-1][1][2])['error'], 'performance')

    def test_registry_updates_health_and_broadcast_failure_does_not_block_receipt(self):
        self.control.handle('/io/registry', [json.dumps(facts())])
        self.control.request('write', json.dumps(write()), self.reply, '192.0.2.1')
        self.errors.side_effect = OSError('unavailable route')
        observed = facts()
        observed['modules']['adc'].update(state='errored', error='write-failed')
        self.control.handle('/io/registry', [json.dumps(observed)])
        self.control.handle('/io/error', ['adc', 'write-failed'])
        self.assertEqual(self.control.snapshot()['modules']['adc']['state'], 'errored')
        self.assertEqual(self.reply.calls[0][1][1], 'err')

    @patch('io_control.time', create=True)
    def test_registry_changes_after_a_quiet_second_are_announced_once_each(self, clock):
        clock.monotonic.return_value = 0.0
        announced = []
        control = IOControl('node-a', self.send, self.errors, timer_factory=Mock(),
                            announce=announced.append)
        self.addCleanup(control.close)
        control.handle('/io/registry', [json.dumps(facts())])
        control.handle('/io/registry', [json.dumps(facts())])
        self.assertEqual(announced, [facts()])
        clock.monotonic.return_value = 1.0
        control.handle('/io/scanned', [json.dumps(facts(True))])
        control.handle('/io/registry', ['{"not": "io"}'])
        scanned = io_protocol.validate_io(facts(True))
        self.assertEqual(announced, [facts(), scanned])
        announced[-1]['modules'].clear()  # a copy, never the live cache
        self.assertEqual(control.snapshot(), scanned)

    def test_announce_failure_does_not_lose_the_registry(self):
        control = IOControl('node-a', self.send, self.errors, timer_factory=Mock(),
                            announce=Mock(side_effect=OSError('unavailable route')))
        self.addCleanup(control.close)
        control.handle('/io/registry', [json.dumps(facts())])
        self.assertEqual(control.snapshot(), facts())

    def test_rejected_create_keeps_authoritative_running_or_missing_state(self):
        for state in ('running', 'missing'):
            observed = facts()
            observed['modules']['adc'].update(state=state, error=None)
            self.control.handle('/io/registry', [json.dumps(observed)])
            self.control.handle('/io/error', ['adc', 'create-failed'])
            self.assertEqual(self.control.snapshot(), observed)

    def test_exact_uid_dispatch_and_report_use_same_io_object(self):
        import test_log_config as fixture
        node = fixture.bopos
        state = SimpleNamespace(uid='node-a', id=-1, groups=(), io_control=self.control)
        from pyOSC3 import OSCMessage
        message = OSCMessage('/all/os/to')
        for value in ('node-b', 'io-scan'):
            message.append(value)
        node.handle_lan_datagram(message.getBinary(), ('192.0.2.1', 1000), self.reply, state)
        self.send.assert_not_called()
        self.assertTrue(node.dispatch_uid_admin('io-scan', [], state, self.reply, '192.0.2.1'))
        self.assertFalse(node.dispatch_uid_admin('io-modules', [], state, self.reply, '192.0.2.1'))
        self.control.handle('/io/scanned', [json.dumps(facts(True))])
        with tempfile.TemporaryDirectory() as root:
            full_state = fixture.Node(root)
            full_state.io_control = self.control
            self.reply.calls.clear()
            with patch.object(node, 'audio_report', return_value={}), \
                    patch.object(node.wifi_config, 'helper_status', return_value={'managed': False}):
                node.report_reply(self.reply, '192.0.2.1', full_state)
            self.assertEqual(json.loads(self.reply.calls[0][1][0])['io'], self.control.snapshot())


class BusInventoryTests(unittest.TestCase):
    def test_kernel_claims_and_skip_are_preserved_without_probing_live_chip(self):
        bus_module = sys.modules['sys_i2c']
        probes = []
        class Bus:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def probe(self, address):
                probes.append(address)
                if address == 0x1a:
                    raise OSError(errno.EBUSY, 'kernel-owned')
                raise OSError(errno.ENXIO, 'empty')
            def read_byte(self, address):
                self.probe(address)
            def i2c_rdwr(self, address):
                self.probe(address)
        with patch.object(bus_module, 'HAVE_SMBUS', True), \
                patch.object(bus_module, 'SMBus', return_value=Bus(), create=True), \
                patch.object(bus_module, 'i2c_msg', SimpleNamespace(write=lambda addr, data: addr), create=True):
            usable, rows = bus_module.scan_inventory(skip=[0x48])
            self.assertTrue(usable)
            self.assertEqual(rows, [{'address': '0x1a', 'claimed': True},
                                    {'address': '0x48', 'claimed': False}])
            self.assertNotIn(0x48, probes)
        with patch.object(bus_module, 'HAVE_SMBUS', True), \
                patch.object(bus_module, 'SMBus', side_effect=PermissionError('denied'), create=True):
            self.assertFalse(bus_module.usable_bus())
            self.assertEqual(bus_module.scan_inventory(), (False, []))


class DashboardIOTests(unittest.IsolatedAsyncioTestCase):
    async def test_device_manifest_optional_flags_are_exposed_and_not_stale(self):
        self.device['params'] = {}
        self.device['report']['patch'] = 'stage'
        row = {'name': 'button', 'type': 'switch', 'address': '0x42', 'optional': True}
        self.dashboard.osc.handle('/os/params', [json.dumps({'params': [], 'io_modules': [row]})], '192.0.2.1')
        self.assertEqual(self.device['io_modules'], [row])
        self.assertEqual(self.device['io_modules_patch'], 'stage')
        self.assertEqual(self.events[-1][1]['io_modules'], [row])
        self.dashboard.osc.handle('/os/params', [json.dumps({'params': []})], '192.0.2.1')
        self.assertEqual(self.device['io_modules'], [])
        self.device['io_modules'] = [row]
        self.dashboard.osc.handle('/os/params', [], '192.0.2.1')
        self.assertEqual(self.device['io_modules'], [])

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        args = SimpleNamespace(data_dir=self.temp.name, devices_file=None,
                               listen_port=15559, send_port=16669, osc_target='192.0.2.255',
                               assets_dir=self.temp.name, patches_dir=self.temp.name)
        self.dashboard = Dashboard(args)
        self.events, self.frames = [], []
        # Async handle_ws awaits Dashboard.broadcast; OSCBridge uses a sync callback.
        async def broadcast(kind, data, **options):
            if kind == 'device_update' and (data.get('io_scan_pending')
                    or data.get('io_write', {}).get('status') == 'pending'):
                self.assertTrue(options.get('priority'))
            self.events.append((kind, copy.deepcopy(data)))
        self.dashboard.broadcast = broadcast
        self.dashboard.osc.broadcast = lambda kind, data: self.events.append((kind, copy.deepcopy(data)))
        self.dashboard.osc.send_for_uid = lambda uid, address, args: self.frames.append((uid, address, args))
        self.dashboard.osc.request = Mock()
        self.device = {'uid': 'node-a', 'id': -1, 'online': True, 'ip': '192.0.2.1',
                       'report': {}, 'virtual': False}
        self.dashboard.state.devices['node-a'] = self.device

    async def asyncTearDown(self):
        self.dashboard.osc.close()
        await self.dashboard.state.close()
        self.temp.cleanup()

    async def test_ws_routes_physical_requests_and_replies_broadcast_io(self):
        dash = self.dashboard
        await dash.handle_ws({'type': 'io_scan', 'data': {'uid': 'node-a'}})
        self.assertEqual(self.frames[-1], ('node-a', '/all/os/to', ['node-a', 'io-scan']))
        dash.osc.handle('/os/io-scan', ['node-a', json.dumps(facts(True))], '192.0.2.1')
        self.assertNotIn(('node-a', 'scan'), dash.osc._io_timeouts)
        self.assertFalse(self.device['io_scan_pending'])
        self.assertTrue(self.events[-1][1]['report']['io']['scanned'])
        await dash.handle_ws({'type': 'io_write', 'data': {'uid': 'node-a', 'config': write()}})
        self.assertEqual(json.loads(self.frames[-1][2][2]), write())
        result = {'name': 'adc', 'command': 'threshold', 'error': None}
        dash.osc.handle('/os/io-write', ['node-a', 'ok', json.dumps(result)], '192.0.2.1')
        self.assertNotIn(('node-a', 'write'), dash.osc._io_timeouts)
        self.assertEqual(self.device['io_write']['status'], 'ok')
        dash.osc.handle('/os/io-error', ['node-a', 'adc', 'write-failed'], '192.0.2.1')
        self.assertEqual(self.device['io_error']['error'], 'write-failed')
        self.assertIsNone(self.device['report']['io']['modules']['adc']['error'])
        self.assertEqual(self.events[-1][0], 'report')

    async def test_missing_receipts_expire_dashboard_pending_state_without_wire_tokens(self):
        dash = self.dashboard
        self.assertGreater(osc_bridge.IO_REQUEST_TIMEOUT_SECONDS, BRIDGE_REPLY_TIMEOUT_SECONDS)
        timed_out = asyncio.Event()
        broadcast = dash.osc.broadcast
        def observe(kind, data):
            broadcast(kind, data)
            if all((data.get('io_' + name) or {}).get('phase') == 'timeout'
                   for name in ('scan', 'write')):
                timed_out.set()
        dash.osc.broadcast = observe
        with patch.object(osc_bridge, 'IO_REQUEST_TIMEOUT_SECONDS', .02):
            await dash.handle_ws({'type': 'io_scan', 'data': {'uid': 'node-a'}})
            await dash.handle_ws({'type': 'io_write', 'data': {'uid': 'node-a', 'config': write()}})
            self.assertTrue(self.device['io_scan_pending'])
            self.assertEqual(self.device['io_write']['status'], 'pending')
            await asyncio.wait_for(timed_out.wait(), 30)
        self.assertFalse(self.device['io_scan_pending'])
        for kind in ('scan', 'write'):
            self.assertEqual(self.device['io_' + kind]['status'], 'err')
            self.assertEqual(self.device['io_' + kind]['phase'], 'timeout')
        self.assertIsNone(self.device['io_write']['error'])
        self.assertEqual(len(self.frames), 2)  # only the original requests
        self.assertFalse(dash.osc._io_timeouts)
        dash.osc.request.assert_called_with('node-a', 'report')

    async def test_performance_receipt_clears_pending_without_module_fault(self):
        dash = self.dashboard
        self.device['report']['io'] = facts(True)
        await dash.handle_ws({'type': 'io_write', 'data': {'uid': 'node-a', 'config': write()}})
        result = {'name': 'adc', 'command': 'threshold', 'error': 'performance'}
        dash.osc.handle('/os/io-write', ['node-a', 'err', json.dumps(result)], '192.0.2.1')
        self.assertEqual(self.device['io_write'], dict(result, status='err'))
        self.assertNotIn(('node-a', 'write'), dash.osc._io_timeouts)
        self.assertEqual(self.device['report']['io'], facts(True))
        self.assertNotIn('io_error', self.device)
        before = len([event for event in self.events if event[0] == 'report'])
        dash.osc.handle('/os/io-error', ['node-a', 'adc', 'performance'], '192.0.2.1')
        self.assertEqual(len([event for event in self.events if event[0] == 'report']), before)
        self.assertNotIn('io_error', self.device)
        self.assertEqual(self.device['report']['io'], facts(True))

    async def test_replaced_and_closed_dashboard_timers_are_cancelled(self):
        dash = self.dashboard
        await dash.handle_ws({'type': 'io_scan', 'data': {'uid': 'node-a'}})
        old = dash.osc._io_timeouts[('node-a', 'scan')]
        await dash.handle_ws({'type': 'io_scan', 'data': {'uid': 'node-a'}})
        self.assertTrue(old.cancelled())
        active = dash.osc._io_timeouts[('node-a', 'scan')]
        dash.osc.close()
        self.assertTrue(active.cancelled())
        self.assertFalse(dash.osc._io_timeouts)

    async def test_unsolicited_io_announcement_replaces_stale_report_io(self):
        dash = self.dashboard
        self.device['report']['io'] = io_protocol.empty_io(1)
        dash.osc.handle('/os/io', ['node-a', json.dumps(facts())], '192.0.2.1')
        self.assertEqual(self.device['report']['io'], facts())
        self.assertEqual(self.events[-1][0], 'report')
        self.assertNotIn('io_scan', self.device)
        before = len(self.events)
        for uid, payload in (('node-b', facts()), ('node-a', {}), ('node-a', [])):
            dash.osc.handle('/os/io', [uid, json.dumps(payload)], '192.0.2.1')
        dash.osc.handle('/os/io', ['node-a'], '192.0.2.1')
        self.assertEqual(self.device['report']['io'], facts())
        self.assertEqual(len(self.events), before)

    async def test_malformed_unknown_or_virtual_receipts_do_not_replace_facts(self):
        dash = self.dashboard
        self.device['report']['io'] = facts(True)
        for uid, payload in (('node-b', facts()), ('node-a', {}), ('node-a', [])):
            dash.osc.handle('/os/io-scan', [uid, json.dumps(payload)], '192.0.2.1')
        self.assertEqual(self.device['report']['io'], facts(True))
        self.assertFalse([event for event in self.events if event[0] == 'report'])
        self.device['virtual'] = True
        dash.osc.handle('/os/io-error', ['node-a', 'adc', 'write-failed'], '192.0.2.1')
        self.assertFalse([event for event in self.events if event[0] == 'report'])


class SimFleetIOTests(unittest.TestCase):
    def test_manifest_presence_is_per_device_and_changes_retire_old_declarations(self):
        row = {'name': 'tilt', 'type': 'lis3dh', 'address': '0x19', 'optional': True}
        fleet = simfleet.SimFleet.__new__(simfleet.SimFleet)
        fleet.args = SimpleNamespace(patches_dir='/fixture')
        first, second = [simfleet.Device(uid, uid, -1, 'abc1234') for uid in ('one', 'two')]
        first.io['bus'] = second.io['bus'] = 1
        first.io_addresses = [{'address': '0x19', 'claimed': False}]
        with patch.object(simfleet.patch_manifest, 'load', return_value=({'io_modules': [row]}, None)):
            fleet.create_manifest_modules(first)
            fleet.create_manifest_modules(second)
        self.assertEqual(first.io['modules']['tilt']['state'], 'running')
        self.assertEqual(second.io['modules']['tilt']['state'], 'missing')
        with patch.object(simfleet.patch_manifest, 'load', return_value=({'io_modules': []}, None)):
            fleet.create_manifest_modules(first)
        self.assertNotIn('tilt', first.io['modules'])

    def test_engine_start_announces_manifest_modules(self):
        row = {'name': 'tilt', 'type': 'lis3dh', 'address': '0x19', 'optional': True}
        device = simfleet.Device('node-a', 'sim1', -1, 'abc1234')
        device.io['bus'] = 1
        device.io_addresses = [{'address': '0x19', 'claimed': False}]
        device.state = 'booting'
        fleet = simfleet.SimFleet.__new__(simfleet.SimFleet)
        fleet.args = SimpleNamespace(patches_dir='/fixture', report_port=15559, target='127.0.0.1')
        fleet.sock = ReplySocket()
        fleet.set_state = Mock()
        with patch.object(simfleet.patch_manifest, 'load', return_value=({'io_modules': [row]}, None)):
            fleet.promote_running(device)
        self.assertEqual(fleet.sock.calls[-1][0], '/os/io')
        self.assertEqual(fleet.sock.calls[-1][1][0], 'node-a')
        self.assertEqual(json.loads(fleet.sock.calls[-1][1][1]), device.io)
        self.assertEqual(device.io['modules']['tilt']['state'], 'running')

    def test_performance_refuses_without_fault_and_keeps_scan_and_exit_working(self):
        device = simfleet.Device('node-a', 'sim1', -1, 'abc1234')
        device.io = facts()
        device.io_addresses = facts(True)['addresses']
        device.performance = True
        fleet = simfleet.SimFleet.__new__(simfleet.SimFleet)
        fleet.args = SimpleNamespace(report_port=15559, target='127.0.0.1')
        fleet.sock = ReplySocket()
        source = ('127.0.0.1', 9999)
        fleet.uid_admin(device, 'io-write', [json.dumps(write())], source)
        self.assertEqual(len(fleet.sock.calls), 1)
        self.assertEqual(fleet.sock.calls[0][:2], ('/os/io-write', ['node-a', 'err',
            json.dumps({'name': 'adc', 'command': 'threshold', 'error': 'performance'})]))
        self.assertEqual(device.io, facts())
        self.assertFalse(device.io_writes)
        fleet.uid_admin(device, 'io-scan', [], source)
        self.assertEqual(fleet.sock.calls[-1][0], '/os/io-scan')
        self.assertTrue(device.io['scanned'])
        fleet.uid_admin(device, 'io-write', ['{}'], source)
        self.assertEqual(json.loads(fleet.sock.calls[-1][1][2])['error'], 'invalid-arguments')
        device.performance = False
        fleet.uid_admin(device, 'io-write', [json.dumps(write())], source)
        self.assertEqual(fleet.sock.calls[-1][1][1], 'ok')
        self.assertEqual(device.io_writes, [write()])

    def test_scan_write_error_report_and_configurable_fake_inventory(self):
        device = simfleet.Device('node-a', 'sim1', -1, 'abc1234')
        device.io = facts()
        device.io_addresses = facts(True)['addresses']
        fleet = simfleet.SimFleet.__new__(simfleet.SimFleet)
        fleet.args = SimpleNamespace(report_port=15559, target='127.0.0.1')
        fleet.start_monotonic = 0
        fleet.sock = ReplySocket()
        source = ('127.0.0.1', 9999)
        fleet.uid_admin(device, 'io-scan', [], source)
        self.assertEqual(fleet.sock.calls[-1][0], '/os/io-scan')
        self.assertTrue(json.loads(fleet.sock.calls[-1][1][1])['scanned'])
        fleet.uid_admin(device, 'io-write', [json.dumps(write())], source)
        self.assertEqual(fleet.sock.calls[-1][1][1], 'ok')
        self.assertEqual(device.io_writes, [write()])
        device.io['bus'] = None
        fleet.uid_admin(device, 'io-write', [json.dumps(write())], source)
        self.assertEqual(fleet.sock.calls[-1][:2], ('/os/io-error', ['node-a', 'adc', 'no-bus']))
        fleet.send_report(device, source)
        report = json.loads(fleet.sock.calls[-1][1][0])
        self.assertFalse(report['has_i2c'])
        self.assertEqual(report['io'], device.io)
        with tempfile.TemporaryDirectory() as root:
            config = Path(root) / 'io.json'
            config.write_text(json.dumps(dict(facts(), addresses=facts(True)['addresses'])))
            args = SimpleNamespace(devices=2, devices_file=None, unresponsive=0,
                                   unassigned=0, wired=0, engine_dead=0, ephemeral=0,
                                   version='abc1234', protocol='v1', state_dir=None,
                                   io_config=str(config))
            devices = simfleet.load_devices(args)
            self.assertEqual(devices[0].io['addresses'], [])
            self.assertEqual(devices[0].io_addresses, io_protocol.validate_io(facts(True))['addresses'])
            devices[0].io['modules']['adc']['error'] = 'write-failed'
            self.assertIsNone(devices[1].io['modules']['adc']['error'])


if __name__ == '__main__':
    unittest.main()
