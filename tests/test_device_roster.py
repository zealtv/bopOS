"""Bound physical boxes remain browsable; forgetting is one saved transaction."""
import copy
import json
import re
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'dashboard'))
from server import Dashboard


class DeviceRosterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.args = Namespace(data_dir=self.temp.name, devices_file=None,
            listen_port=0, send_port=0, osc_target='127.0.0.1',
            assets_dir=self.temp.name, patches_dir=self.temp.name)
        self.dash = Dashboard(self.args)
        self.dash.broadcast = AsyncMock()
        self.dash.ws_error = AsyncMock()
        self.dash.osc.unassign = AsyncMock(return_value=True)
        self.dash.replay_current_assignments = unittest.mock.Mock()
        self.uid = '02:53:49:4d:00:02'
        self.dash.state.seats['12'] = {'id': 12, 'name': 'North', 'bound': self.uid,
            'params': {}, 'groups': []}
        self.dash.state.ensure_device_alias(self.uid)
        self.dash.state.save()

    async def asyncTearDown(self):
        self.dash.osc.close()
        await self.dash.state.close()
        self.temp.cleanup()

    async def test_bound_box_after_restart_and_live_observations(self):
        restarted = Dashboard(self.args)
        try:
            self.assertEqual(restarted.state.devices, {})
            box = (await restarted.public_state())['devices'][self.uid]
            self.assertFalse(box['online'])
            self.assertIsNone(box['last_seen'])
            self.assertIsNone(box['version'])
            self.assertIsNone(box['assets'])
            self.assertEqual(box['alias'], self.dash.state.alias_for(self.uid))
            self.assertEqual(restarted.state.devices, {})
            self.assertIs(restarted.osc.state.devices, restarted.state.devices)
            self.assertEqual(restarted.distribution_targets('all'), [])
            self.assertEqual(restarted.distribution_targets(self.uid), [])
            # A real observation always wins over a placeholder, even offline.
            observed = restarted.state.ensure(self.uid)
            observed.update(last_seen=123, version='abc1234', assets=[{'slot': 'clips'}])
            box = (await restarted.public_state())['devices'][self.uid]
            self.assertEqual((box['last_seen'], box['version'], box['assets']),
                             (123, 'abc1234', [{'slot': 'clips'}]))
        finally:
            restarted.osc.close()
            await restarted.state.close()

    async def test_forget_bound_and_unbound_boxes(self):
        for bound, online in ((True, False), (True, True), (False, False), (False, True)):
            with self.subTest(bound=bound, online=online):
                self.dash.state.seats['12']['bound'] = self.uid if bound else None
                self.dash.state.ensure_device_alias(self.uid)
                self.dash.state.ensure(self.uid).update(online=online)
                self.dash.ws_error.reset_mock()
                self.dash.osc.unassign.reset_mock()
                await self.dash._ws_forget_device('forget_device', {'uid': self.uid}, None)
                self.assertIsNone(self.dash.state.seats['12']['bound'])
                self.assertNotIn(self.uid, self.dash.state.devices)
                self.assertNotIn(self.uid, self.dash.state.device_registry)
                self.assertEqual(self.dash.osc.unassign.await_count, int(bound and online))
                self.dash.ws_error.assert_not_awaited()
                self.assertNotIn(self.uid, json.loads(Path(self.dash.state.registry_path).read_text()))

    async def test_forget_unheard_bound_box(self):
        await self.dash._ws_forget_device('forget_device', {'uid': self.uid}, None)
        self.assertIsNone(self.dash.state.seats['12']['bound'])
        self.assertNotIn(self.uid, (await self.dash.public_state())['devices'])

    async def test_forgotten_offline_box_returns_with_stale_assignment(self):
        self.dash.state.ensure(self.uid).update(id=12, online=False)
        await self.dash._ws_forget_device('forget_device', {'uid': self.uid}, None)
        self.assertNotIn(self.uid, self.dash.state.devices)
        self.assertNotIn(self.uid, self.dash.state.device_registry)
        self.dash.ws_error.assert_not_awaited()
        bridge = self.dash.osc
        # Keep the real heartbeat/reconciliation path, recording only its
        # transport boundary. No sockets or real nodes participate.
        with patch.object(bridge, '_send_to', return_value=True) as sent, \
                patch.object(bridge, 'observe_lan_peer'), \
                patch.object(bridge, 'broadcast', Mock()):
            bridge.handle('/hb', [self.uid, 12, 'abc1234', 1], '192.0.2.4')
            device = self.dash.state.devices[self.uid]
            self.assertTrue(device['online'])
            self.assertEqual(device['id'], -1)
            self.assertTrue(device['revoking_assignment'])
            self.assertIsNone(self.dash.state.seats['12']['bound'])
            self.assertTrue(any(call.args[:2] == ('/all/os/to', [self.uid, 'unassign'])
                                for call in sent.call_args_list))
            self.assertFalse(any(call.args[0] == '/all/os/assign' for call in sent.call_args_list))
            self.assertEqual(self.dash.distribution_targets('all'), [])
            self.assertEqual(self.dash.distribution_targets(self.uid), [])
            bridge.handle('/hb', [self.uid, -1, 'abc1234', 1], '192.0.2.4')
            self.assertEqual(device['id'], -1)
            self.assertFalse(device['revoking_assignment'])
            self.assertIsNone(self.dash.state.seat_for_uid(self.uid))
            self.assertIsNone(self.dash.state.seats['12']['bound'])

    async def test_save_failure_restores_binding_registry_and_device(self):
        for online in (False, True):
            with self.subTest(online=online):
                self.dash.state.ensure(self.uid).update(online=online)
                before = copy.deepcopy(self.dash.state.data)
                project_before = Path(self.dash.state.path).read_bytes()
                registry_before = Path(self.dash.state.registry_path).read_bytes()
                with patch.object(self.dash.state, 'save', side_effect=OSError('disk full')):
                    await self.dash._ws_forget_device('forget_device', {'uid': self.uid}, None)
                self.assertEqual(self.dash.state.data, before)
                self.assertEqual(Path(self.dash.state.path).read_bytes(), project_before)
                self.assertEqual(Path(self.dash.state.registry_path).read_bytes(), registry_before)
                self.dash.replay_current_assignments.assert_called()
                self.assertIn('Could not forget', self.dash.ws_error.await_args.args[1])
                self.dash.broadcast.assert_not_awaited()

    async def test_unassignment_refusal_keeps_bound_box(self):
        self.dash.state.ensure(self.uid).update(online=True)
        self.dash.osc.unassign.return_value = False
        before = copy.deepcopy(self.dash.state.data)
        await self.dash._ws_forget_device('forget_device', {'uid': self.uid}, None)
        self.dash.osc.unassign.assert_awaited_once_with(self.uid)
        self.assertEqual(self.dash.state.data, before)
        self.dash.broadcast.assert_not_awaited()


class DeviceFilterTests(unittest.TestCase):
    def test_fuzzy_alias_hostname_and_seat_number(self):
        source = (ROOT / 'dashboard/static/js/dashboard-devices.js').read_text()
        match = re.search(r'^function deviceMatchesFilter\(.*?^}', source, re.M | re.S)
        self.assertIsNotNone(match, 'deviceMatchesFilter missing')
        script = '''const installation = {};
const Identity = {primary: d => d.alias};
''' + match.group() + '''
const d = {alias:'Freda Sparks', hostname:'north-speaker'};
const seat = {id:12};
console.log(JSON.stringify(['', 'spar', 'F S', 'NRTH', '12', '2', 'zzz', '13'].map(q => deviceMatchesFilter(d, seat, q))));
console.log(JSON.stringify(deviceMatchesFilter(d, null, '12')));
'''
        result = subprocess.run(['node', '-e', script], check=True, capture_output=True, text=True)
        lines = result.stdout.splitlines()
        self.assertEqual(json.loads(lines[0]), [True, True, True, True, True, True, False, False])
        self.assertFalse(json.loads(lines[1]))


if __name__ == '__main__':
    unittest.main()
