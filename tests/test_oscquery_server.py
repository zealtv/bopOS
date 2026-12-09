"""The OSCQuery HTTP listener on a real Dashboard object and a private port (contract §4.3)."""
import asyncio
from argparse import Namespace
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'dashboard'))

import oscquery_lint as lint
import oscquery_server
from server import Dashboard  # noqa: E402

PATCH = {
    'engine': 'test', 'entrypoint': 'main.bin', 'caps': [], 'slots': [],
    'controls': [
        {'name': 'gain', 'kind': 'float', 'min': 0, 'max': 1, 'default': 0.5,
         'description': 'Output level'},
        {'name': 'rate', 'kind': 'float', 'min': 0, 'max': 10, 'default': 1},
        {'name': 'colour', 'kind': 'enum', 'options': ['warm', 'cool'], 'default': 0},
        {'name': 'snap', 'kind': 'event', 'fields': []},
        {'name': 'play', 'kind': 'event', 'fields': [{'name': 'clip', 'kind': 'int', 'min': 0, 'max': 15}]},
    ],
}


async def fetch(port, raw):
    """(status, headers, body bytes) for one raw request sent to localhost."""
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    writer.write(raw)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    head, _, body = data.partition(b'\r\n\r\n')
    lines = head.decode('ascii').split('\r\n')
    status = int(lines[0].split(' ')[1])
    headers = {key.lower(): value for key, value in (line.split(': ', 1) for line in lines[1:])}
    return status, headers, body


def get(port, target, method='GET'):
    return fetch(port, f'{method} {target} HTTP/1.1\r\nHost: x\r\n\r\n'.encode())


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        base = self.temporary.name
        patch = os.path.join(base, 'patches', 'choir')
        os.makedirs(patch)
        with open(os.path.join(patch, 'main.bin'), 'wb') as target:
            target.write(b'x')
        with open(os.path.join(patch, 'bopos.patch.json'), 'w', encoding='utf-8') as target:
            json.dump(PATCH, target)
        self.dashboard = Dashboard(Namespace(
            data_dir=base, devices_file=os.path.join(base, 'devices.json'),
            listen_port=15558, send_port=16668, osc_target='127.0.0.1',
            assets_dir=os.path.join(base, 'assets'), patches_dir=os.path.join(base, 'patches'),
            input_port=15559, oscquery_port=0))
        data = self.dashboard.state.data
        data['fleet_patch'] = {'name': 'choir', 'fingerprint': 'a' * 64, 'staged_at': time.time()}
        data['groups'] = {'0': {'id': 0, 'name': 'strings'}}
        data['seats'] = {'0': {'id': 0, 'name': 'door', 'groups': [0], 'params': {'gain': 0.25}},
                         '1': {'id': 1, 'name': '', 'groups': [0], 'params': {'gain': 0.25}}}
        self.registrar = mock.Mock()
        async def sent():
            return None
        self.registrar.async_register_service = mock.AsyncMock(side_effect=lambda *a, **k: sent())
        self.registrar.async_unregister_service = mock.AsyncMock(side_effect=lambda *a, **k: sent())
        self.registrar.async_close = mock.AsyncMock()
        factory = mock.patch.object(oscquery_server, 'AsyncZeroconf', return_value=self.registrar, create=True)
        self.registrar_factory = factory.start()
        self.addCleanup(factory.stop)
        addresses = mock.patch.object(oscquery_server, 'lan_addresses', return_value=['192.0.2.4'], create=True)
        addresses.start()
        self.addCleanup(addresses.stop)
        await self.dashboard.start_oscquery()
        self.port = self.dashboard.oscquery.port
        await self.finish_mdns()

    async def asyncTearDown(self):
        await self.dashboard.oscquery.close()
        self.dashboard.osc.close()
        await self.dashboard.state.close()
        self.temporary.cleanup()

    async def finish_mdns(self):
        task = getattr(self.dashboard.oscquery, 'mdns_task', None)
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), 1)

    async def tree(self, target='/'):
        status, _, body = await get(self.port, target)
        self.assertEqual(status, 200, target)
        return lint.loads(body.decode('utf-8'))

    async def test_mdns_registers_the_bound_http_port_and_unregisters_on_close(self):
        self.registrar.async_register_service.assert_awaited_once()
        call = self.registrar.async_register_service.call_args
        info = call.args[0]
        self.assertEqual(info.type, '_oscjson._tcp.local.')
        self.assertEqual(info.name, 'bopOS._oscjson._tcp.local.')
        self.assertEqual(info.port, self.port)
        self.assertEqual(info.parsed_addresses(), ['192.0.2.4'])
        self.assertTrue(call.kwargs['allow_name_change'])
        await self.dashboard.oscquery.start()  # starting twice keeps one listener and registration
        self.registrar.async_register_service.assert_awaited_once()
        await self.dashboard.oscquery.close()
        self.registrar.async_unregister_service.assert_awaited_once_with(info)
        self.registrar.async_close.assert_awaited_once()
        await self.dashboard.oscquery.close()
        self.registrar.async_close.assert_awaited_once()
        with self.assertRaises(OSError):
            await asyncio.open_connection('127.0.0.1', self.port)

    async def test_mdns_has_nonempty_txt_for_system_resolvers(self):
        info = self.registrar.async_register_service.call_args.args[0]
        self.assertEqual(info.properties, {b'txtvers': b'1'})
        self.assertEqual(info.text, b'\x09txtvers=1')

    async def test_mdns_can_be_disabled_without_opening_a_registrar(self):
        await self.dashboard.oscquery.close()
        self.registrar_factory.reset_mock()
        self.dashboard.oscquery = oscquery_server.OSCQueryServer(self.dashboard, 0, advertise=False)
        await self.dashboard.oscquery.start()
        self.registrar_factory.assert_not_called()
        self.assertEqual((await get(self.dashboard.oscquery.port, '/'))[0], 200)

    async def test_mdns_failure_is_one_notice_and_leaves_http_and_input_working(self):
        await self.dashboard.oscquery.close()
        self.registrar.reset_mock()
        self.registrar.async_register_service.side_effect = OSError('multicast unavailable')
        for _ in range(2):
            with self.assertLogs('bopos.oscquery', 'ERROR'):
                await self.dashboard.start_oscquery()
                await self.finish_mdns()
            self.assertTrue(self.dashboard.oscquery.bound)
            self.assertEqual((await get(self.dashboard.oscquery.port, '/'))[0], 200)
            await self.dashboard.oscquery.close()
        self.assertEqual(self.registrar.async_close.await_count, 2)
        self.assertEqual(self.registrar.async_unregister_service.await_count, 0)
        self.assertEqual(self.dashboard.state.data['notices'], [
            'OSCQuery could not advertise bopOS on the local network (multicast unavailable). '
            f'The description still works at its HTTP address on TCP port {self.port}, '
            'and the OSC input is unaffected.'])
        self.dashboard.osc.send = mock.Mock()
        self.dashboard.osc_input.handle('/0/gain', [0.9], 'ip')
        self.assertEqual(self.dashboard.state.data['seats']['0']['params']['gain'], 0.9)

    async def test_start_returns_before_registration_completes_and_close_cancels_it(self):
        await self.dashboard.oscquery.close()
        self.registrar.reset_mock()
        entered, release = asyncio.Event(), asyncio.Event()
        async def pending(*args, **kwargs):
            entered.set()
            await release.wait()
            return asyncio.sleep(0)
        self.registrar.async_register_service.side_effect = pending
        start = asyncio.create_task(self.dashboard.oscquery.start())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            self.assertTrue(start.done(), 'HTTP startup waits for the mDNS probe')
            self.assertEqual((await get(self.port, '/'))[0], 200)
            task = self.dashboard.oscquery.mdns_task
            self.assertFalse(task.done())
            await asyncio.wait_for(self.dashboard.oscquery.close(), 1)
            self.assertTrue(task.cancelled())
            self.registrar.async_close.assert_awaited_once()
            self.assertFalse(self.dashboard.oscquery.bound)
            self.assertIsNone(self.dashboard.oscquery.mdns_task)
            self.registrar_factory.reset_mock()
            await self.dashboard.oscquery.start()
            await self.dashboard.oscquery.close()  # cancel before the task first runs
            self.registrar_factory.assert_not_called()
            cleanup_entered, cleaned = asyncio.Event(), asyncio.Event()
            async def closing():
                if not cleanup_entered.is_set():
                    cleanup_entered.set()
                    await asyncio.Event().wait()
                cleaned.set()
            self.registrar.async_close.side_effect = closing
            self.registrar.async_register_service.side_effect = OSError('registration failed')
            await self.dashboard.oscquery.start()
            await asyncio.wait_for(cleanup_entered.wait(), 1)
            await asyncio.wait_for(self.dashboard.oscquery.close(), 1)
            self.assertTrue(cleaned.is_set(), 'shutdown lost a registrar during failure cleanup')
        finally:
            release.set()
            await start
            await self.dashboard.oscquery.close()

    async def test_snapshot_shows_the_actual_renamed_instance(self):
        await self.dashboard.oscquery.close()
        async def renamed(info, **kwargs):
            info.name = 'bopOS-2._oscjson._tcp.local.'
            return asyncio.sleep(0)
        self.registrar.async_register_service.side_effect = renamed
        await self.dashboard.oscquery.start()
        await self.finish_mdns()
        self.assertEqual((await self.dashboard.public_state())['osc_input']['oscquery_name'], 'bopOS-2')
        await self.dashboard.oscquery.close()
        self.assertIsNone((await self.dashboard.public_state())['osc_input']['oscquery_name'])

    async def test_failed_announcement_notice_uses_the_actual_renamed_instance(self):
        await self.dashboard.oscquery.close()
        async def failed():
            raise OSError('announcement failed')
        async def renamed(info, **kwargs):
            info.name = 'bopOS-2._oscjson._tcp.local.'
            return failed()
        self.registrar.async_register_service.side_effect = renamed
        with self.assertLogs('bopos.oscquery', 'ERROR'):
            await self.dashboard.oscquery.start()
            await self.finish_mdns()
        self.assertEqual(self.dashboard.state.data['notices'], [
            'OSCQuery could not advertise bopOS-2 on the local network (announcement failed). '
            f'The description still works at its HTTP address on TCP port {self.port}, '
            'and the OSC input is unaffected.'])
        self.assertEqual((await get(self.port, '/'))[0], 200)

    async def test_no_usable_addresses_keeps_http_up_and_reports_a_notice(self):
        await self.dashboard.oscquery.close()
        self.registrar_factory.reset_mock()
        with mock.patch.object(oscquery_server, 'lan_addresses', return_value=[]):
            with self.assertLogs('bopos.oscquery', 'ERROR'):
                await self.dashboard.oscquery.start()
                await self.finish_mdns()
        self.registrar_factory.assert_not_called()
        self.assertEqual((await get(self.port, '/'))[0], 200)
        self.assertIn('no usable LAN IPv4 address', self.dashboard.state.data['notices'][0])
        self.assertIsNone((await self.dashboard.public_state())['osc_input']['oscquery_name'])

    async def test_mdns_cleanup_failure_still_closes_its_resources_and_http(self):
        self.registrar.async_unregister_service.side_effect = OSError('goodbye failed')
        with self.assertLogs('bopos.oscquery', 'ERROR'):
            await self.dashboard.oscquery.close()
        self.registrar.async_close.assert_awaited_once()
        self.assertFalse(self.dashboard.oscquery.bound)

    async def test_binds_an_ephemeral_port_on_every_interface_and_serves_the_tree(self):
        self.assertNotEqual(self.port, 0)
        self.assertEqual(self.dashboard.oscquery.server.sockets[0].getsockname()[0], '0.0.0.0')
        status, headers, body = await get(self.port, '/')
        self.assertEqual(status, 200)
        self.assertEqual(headers['content-type'], 'application/json')
        self.assertEqual(headers['cache-control'], 'no-store')
        self.assertEqual(headers['access-control-allow-origin'], '*')
        self.assertEqual(int(headers['content-length']), len(body))
        tree = lint.loads(body.decode('utf-8'))
        lint.lint(tree)
        self.assertEqual(list(tree['CONTENTS']), ['bop', 'point', 'all', 'strings', '0', '1'])
        self.assertIn('Now: Live, patch choir, 2 Seats, 1 group.', tree['DESCRIPTION'])

    async def test_a_subtree_an_attribute_host_info_and_the_statuses(self):
        subtree = await self.tree('/strings')
        self.assertEqual(subtree['FULL_PATH'], '/strings')
        status, _, body = await get(self.port, '/0/gain?VALUE')
        self.assertEqual((status, json.loads(body)), (200, {'VALUE': [0.25]}))
        status, _, body = await get(self.port, '/anything?HOST_INFO')
        info = json.loads(body)
        self.assertEqual((status, info['NAME'], info['OSC_PORT'], info['OSC_TRANSPORT']),
                         (200, 'bopOS', 15559, 'UDP'))
        self.assertEqual((await get(self.port, '/nowhere'))[0], 404)
        self.assertEqual((await get(self.port, '/nowhere?VALUE'))[0], 404)
        status, headers, body = await get(self.port, '/0/snap?VALUE')
        self.assertEqual((status, body), (204, b''))
        self.assertNotIn('content-length', headers)
        self.assertEqual((await get(self.port, '/0/gain?UNIT'))[0], 400)
        status, _, body = await get(self.port, '/all/gain?VALUE')
        self.assertEqual((status, json.loads(body)), (200, {'VALUE': [0.25]}))  # both Seats agree
        self.dashboard.state.data['seats']['1']['params']['gain'] = 0.75
        self.assertEqual((await get(self.port, '/all/gain?VALUE'))[0], 204)  # now they differ

    async def test_percent_encoded_paths_read_the_same_node(self):
        self.assertEqual((await self.tree('/%73trings/gain'))['FULL_PATH'], '/strings/gain')

    async def test_head_options_and_other_methods(self):
        status, headers, body = await get(self.port, '/', method='HEAD')
        self.assertEqual((status, body), (200, b''))
        self.assertGreater(int(headers['content-length']), 1000)
        status, headers, _ = await get(self.port, '/', method='OPTIONS')
        self.assertEqual(status, 204)
        self.assertEqual(headers['allow'], 'GET, HEAD, OPTIONS')
        for method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            status, headers, _ = await get(self.port, '/bop/mute', method=method)
            self.assertEqual((status, headers['allow']), (405, 'GET, HEAD, OPTIONS'), method)
        self.assertEqual(self.dashboard.state.data.get('muted'), False)  # nothing changed

    async def test_malformed_and_oversized_requests_never_hurt(self):
        self.assertEqual((await fetch(self.port, b'nonsense\r\n\r\n'))[0], 400)
        self.assertEqual((await fetch(self.port, b'GET / HTTP/2.0\r\n\r\n'))[0], 400)
        self.assertEqual((await fetch(self.port, b'GET /x\xff HTTP/1.1\r\n\r\n'))[0], 400)
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        writer.write(b'GET / HTTP/1.1\r\nX: ' + b'a' * 20000 + b'\r\n\r\n')
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(), 10), b'')  # closed without an answer
        writer.close()
        self.assertEqual((await get(self.port, '/'))[0], 200)  # still serving

    async def test_the_tree_follows_state_on_the_next_request(self):
        data = self.dashboard.state.data
        data['groups']['0']['name'] = 'cello'
        data['seats']['1']['params']['gain'] = 0.75
        data['master'], data['muted'], data['event_lead_ms'] = 0.5, True, 250
        tree = await self.tree()
        self.assertIn('cello', tree['CONTENTS'])
        self.assertNotIn('strings', tree['CONTENTS'])
        self.assertEqual(tree['CONTENTS']['1']['CONTENTS']['gain']['VALUE'], [0.75])
        self.assertNotIn('VALUE', tree['CONTENTS']['cello']['CONTENTS']['gain'])
        bop = tree['CONTENTS']['bop']['CONTENTS']
        self.assertEqual([bop['master']['VALUE'], bop['mute']['VALUE'], bop['lead']['VALUE']],
                         [[0.5], [1], [250]])
        data['seats']['2'] = {'id': 2, 'name': 'new', 'groups': [], 'params': {}}
        self.assertIn('2', (await self.tree())['CONTENTS'])

    async def test_a_running_lfo_leaves_that_value_out(self):
        data = self.dashboard.state.data
        self.assertEqual((await get(self.port, '/0/gain?VALUE'))[0], 200)
        self.dashboard.osc.record_param_for(
            [data['seats']['0']], 'gain', ['lfo', 'sine', 0, 1, '4s'])
        self.assertEqual((await get(self.port, '/0/gain?VALUE'))[0], 204)
        self.assertEqual((await get(self.port, '/1/gain?VALUE'))[0], 200)

    async def test_patch_edit_describes_the_edited_patch_and_the_audition_target(self):
        data = self.dashboard.state.data
        data['supervisor'] = {'mode': 'edit'}
        data['editor']['patch'] = 'choir'
        data['editor']['params'] = {'gain': 0.9}
        tree = await self.tree()
        lint.lint(tree)
        self.assertIn('In Patch Edit only all and 0 reach the audition engine.', tree['DESCRIPTION'])
        self.assertEqual(list(tree['CONTENTS']), ['bop', 'point', 'all', 'strings', '0', '1'])
        gain = lambda target: tree['CONTENTS'][target]['CONTENTS']['gain']
        self.assertEqual((gain('all')['VALUE'], gain('0')['VALUE']), ([0.9], [0.9]))
        self.assertNotIn('VALUE', gain('1'))
        self.assertNotIn('VALUE', gain('strings'))
        data['editor']['patch'] = None  # Patch Edit with no patch open: targets, nothing under them
        tree = await self.tree()
        self.assertEqual(tree['CONTENTS']['all']['CONTENTS'], {})
        lint.lint(tree)

    async def until(self, predicate, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate():
                return True
            await asyncio.sleep(.05)
        return predicate()

    async def test_a_client_that_never_reads_is_dropped_after_the_write_timeout(self):
        data = self.dashboard.state.data
        for number in range(2, 1500):  # a tree of several megabytes
            data['seats'][str(number)] = {'id': number, 'name': '', 'groups': [], 'params': {}}
        whole = len((await get(self.port, '/'))[2])
        self.assertGreater(whole, 2_000_000)
        server = self.dashboard.oscquery
        loop = asyncio.get_running_loop()
        with mock.patch.object(oscquery_server, 'WRITE_TIMEOUT', 0.5), socket.socket() as client:
            client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            client.setblocking(False)
            await loop.sock_connect(client, ('127.0.0.1', self.port))
            await loop.sock_sendall(client, b'GET / HTTP/1.1\r\nHost: x\r\n\r\n')
            self.assertTrue(await self.until(lambda: server.connections == 1))
            await asyncio.sleep(.2)
            self.assertEqual(server.connections, 1)  # stuck in the write, not yet timed out
            self.assertTrue(await self.until(lambda: server.connections == 0))  # dropped
            received = 0
            try:
                while True:  # what the dropped client got is cut short
                    chunk = await asyncio.wait_for(loop.sock_recv(client, 1 << 20), 5)
                    if not chunk:
                        break
                    received += len(chunk)
            except ConnectionError:
                pass
            self.assertLess(received, whole)
        self.assertEqual((await get(self.port, '/bop'))[0], 200)  # still serving

    async def test_connections_are_capped_and_the_cap_frees_up(self):
        server = self.dashboard.oscquery
        with mock.patch.object(oscquery_server, 'MAX_CONNECTIONS', 2):
            idle = [await asyncio.open_connection('127.0.0.1', self.port) for _ in range(2)]
            self.assertTrue(await self.until(lambda: server.connections == 2))
            reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
            try:
                refused = await asyncio.wait_for(reader.read(), 5)
            except ConnectionError:
                refused = b''
            self.assertEqual(refused, b'')  # turned away without an answer
            self.assertEqual(server.connections, 2)
            writer.close()
            for _, held in idle:
                held.close()
            self.assertTrue(await self.until(lambda: server.connections == 0))
            self.assertEqual((await get(self.port, '/'))[0], 200)

    def values(self, path):
        return get(self.port, path + '?VALUE')

    async def test_a_stop_sent_to_the_input_stores_what_the_ui_stop_stores(self):
        dash = self.dashboard
        dash.osc.send = mock.Mock()
        seat = dash.state.data['seats']['0']
        dash.osc_input.handle('/0/gain', [0.9, '10s'], 'ip')
        self.assertEqual(json.loads((await self.values('/0/gain'))[2]), {'VALUE': [0.9]})  # the destination
        dash.osc_input.handle('/0/gain', ['stop'], 'ip')
        status, _, body = await self.values('/0/gain')
        # The fade froze near where it began (0.25), not at the destination it never reached.
        self.assertEqual(status, 200)
        self.assertLess(abs(json.loads(body)['VALUE'][0] - 0.25), 0.1)
        self.assertNotIn('gain', dash.osc.automation.get('0', {}))
        self.assertLess(abs(seat['params']['gain'] - 0.25), 0.1)

    async def test_a_stop_after_a_free_lfo_leaves_the_value_unknown(self):
        dash = self.dashboard
        dash.osc.send = mock.Mock()
        seat = dash.state.data['seats']['1']  # stored 0.25 before the generator
        dash.osc_input.handle('/1/gain', ['lfo', 'sine', 0, 1, '4s', 'f'], 'ip')
        self.assertEqual((await self.values('/1/gain'))[0], 204)  # driven
        dash.osc_input.handle('/1/gain', ['stop'], 'ip')
        self.assertNotIn('gain', dash.osc.automation.get('1', {}))
        self.assertIsNone(seat['params']['gain'])  # each device froze on its own phase
        self.assertEqual((await self.values('/1/gain'))[0], 204)  # not the stale 0.25 or the default

    async def test_the_snapshot_carries_the_port_for_the_osc_tab(self):
        self.assertEqual((await self.dashboard.public_state())['osc_input']['oscquery_port'], self.port)


class AddressTests(unittest.TestCase):
    def test_only_usable_ipv4_addresses_are_advertised_once(self):
        ipv4 = lambda value: SimpleNamespace(ip=value, is_IPv4=True)
        ips = [ipv4(value) for value in ('127.0.0.1', '169.254.3.4', '0.0.0.0',
                                        '192.0.2.4', '10.0.0.2', '192.0.2.4')]
        ips.append(SimpleNamespace(ip=('fe80::1', 0, 0), is_IPv4=False))
        with mock.patch.object(oscquery_server.ifaddr, 'get_adapters',
                               return_value=[SimpleNamespace(ips=ips)]):
            self.assertEqual(oscquery_server.lan_addresses(), ['10.0.0.2', '192.0.2.4'])


class BindFailureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        factory = mock.patch.object(oscquery_server, 'AsyncZeroconf')
        self.registrar_factory = factory.start()
        self.addCleanup(factory.stop)
        self.addCleanup(self.registrar_factory.assert_not_called)

    async def test_a_port_out_of_range_is_a_notice_too(self):
        with tempfile.TemporaryDirectory() as base:
            dashboard = Dashboard(Namespace(
                data_dir=base, devices_file=os.path.join(base, 'devices.json'),
                listen_port=15562, send_port=16670, osc_target='127.0.0.1',
                assets_dir=os.path.join(base, 'assets'), patches_dir=os.path.join(base, 'patches'),
                input_port=15563, oscquery_port=70000))
            try:
                with self.assertLogs('bopos.dashboard', 'ERROR'):
                    await dashboard.start_oscquery()  # neither OverflowError nor ValueError escapes
                self.assertFalse(dashboard.oscquery.bound)
                self.assertIn('TCP port 70000', dashboard.state.data['notices'][0])
            finally:
                dashboard.osc.close()
                await dashboard.state.close()

    async def test_a_taken_port_logs_and_raises_a_notice_but_never_stops_the_dashboard(self):
        with tempfile.TemporaryDirectory() as base, socket.socket() as taken:
            taken.bind(('0.0.0.0', 0))
            taken.listen()
            port = taken.getsockname()[1]
            dashboard = Dashboard(Namespace(
                data_dir=base, devices_file=os.path.join(base, 'devices.json'),
                listen_port=15560, send_port=16669, osc_target='127.0.0.1',
                assets_dir=os.path.join(base, 'assets'), patches_dir=os.path.join(base, 'patches'),
                input_port=15561, oscquery_port=port))
            try:
                with self.assertLogs('bopos.dashboard', 'ERROR'):
                    await dashboard.start_oscquery()  # does not raise
                self.assertFalse(dashboard.oscquery.bound)
                notices = dashboard.state.data['notices']
                self.assertEqual(len(notices), 1)
                self.assertIn(f'TCP port {port}', notices[0])
                self.assertIn('UDP port 15561', notices[0])
                self.assertIsNone((await dashboard.public_state())['osc_input']['oscquery_port'])
                with self.assertLogs('bopos.dashboard', 'ERROR'):
                    await dashboard.start_oscquery()  # the same notice is not repeated
                self.assertEqual(len(dashboard.state.data['notices']), 1)
                await dashboard.oscquery.close()  # closing what never bound is quiet
            finally:
                dashboard.osc.close()
                await dashboard.state.close()


if __name__ == '__main__':
    unittest.main()
