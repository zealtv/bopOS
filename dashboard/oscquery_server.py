"""The HTTP listener that serves the OSCQuery tree of the outside input.

Read-only: GET, HEAD and OPTIONS. Nothing sent here changes state or sends
OSC. It binds every interface, as the UDP input does, whatever `--host` says
(contract §4.3). The tree and its rules live in `oscquery.py`; this file only
carries them over a socket, one request to a connection.
"""
import asyncio
import contextlib
import ipaddress
import json
import logging
import time
import uuid
from urllib.parse import unquote, urlsplit

import ifaddr
from zeroconf import IPVersion, ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

import osc_input
import oscquery

LOG = logging.getLogger('bopos.oscquery')
HEAD_LIMIT = 8192          # bytes of request line and headers a client may send
HEAD_TIMEOUT = 5.0         # seconds a client has to send them
WRITE_TIMEOUT = 10.0       # seconds a client has to take the reply; then it is dropped
MAX_CONNECTIONS = 64       # open at once; the next is refused (the tree can be megabytes)
MODES = {'off': 'Live', 'simulate': 'Simulation', 'edit': 'Patch Edit'}
REASONS = {200: 'OK', 204: 'No Content', 400: 'Bad Request', 404: 'Not Found',
           405: 'Method Not Allowed', 500: 'Internal Server Error'}
ALLOW = 'GET, HEAD, OPTIONS'
SERVICE_TYPE = '_oscjson._tcp.local.'


def documents(app):
    """(tree, HOST_INFO) from the dashboard's current state."""
    state = app.state
    mode = app.supervisor_mode
    editing = mode == 'edit'
    manifest = app.osc_input.active_manifest()
    groups = state.data.get('groups', {})
    reference = osc_input.reference(manifest, groups)
    patch = (state.data.get('editor', {}).get('patch') if editing
             else (state.data.get('fleet_patch') or {}).get('name'))
    seats = [{'id': seat['id'], 'name': seat.get('name') or '',
              'groups': list(seat.get('groups', ())), 'params': seat.get('params') or {}}
             for seat in state.seats.values()]
    targets = list(state.seats.values())
    editor = None
    if editing:
        editor_seat = app.editor_target()
        editor, targets = editor_seat['params'], [editor_seat] + targets
    declarations = {item['identity']: item for item in reference['params']}
    driven = oscquery.driven_by_generator(app.osc.automation, targets, declarations, time.time())
    root = oscquery.tree(
        reference, seats, MODES.get(mode, mode), patch,
        master=state.data.get('master', 1.0), muted=state.data.get('muted', False),
        lead_ms=state.data.get('event_lead_ms', 500), editor=editor, driven=driven)
    return root, oscquery.host_info(app.osc_input.port)


def lan_addresses():
    """IPv4 addresses of this host, matching the HTTP listener's address family."""
    return sorted({ip.ip for adapter in ifaddr.get_adapters() for ip in adapter.ips
                   if ip.is_IPv4 and not ipaddress.ip_address(ip.ip).is_loopback
                   and not ipaddress.ip_address(ip.ip).is_unspecified
                   and not ipaddress.ip_address(ip.ip).is_link_local})


class OSCQueryServer:
    def __init__(self, dashboard, port=5552, advertise=True, instance_name='bopOS'):
        self.dashboard, self.port = dashboard, port
        self.server = None
        self.bound = False
        self.connections = 0
        self.advertise, self.instance_name = advertise, instance_name
        self.registrar = None
        self.service = None
        self.registered = False
        self.mdns_task = None

    async def start(self):
        """Listen on every interface. Raises OSError when the port is taken."""
        if self.bound:
            return
        self.server = await asyncio.start_server(
            self.serve, host='0.0.0.0', port=self.port, limit=HEAD_LIMIT)
        self.port = self.server.sockets[0].getsockname()[1]
        self.bound = True
        if self.advertise:
            self.mdns_task = asyncio.create_task(self._advertise())

    @property
    def advertised_name(self):
        """The registered instance, including zeroconf's collision rename."""
        return self.service.name.removesuffix('.' + SERVICE_TYPE) if self.registered else None

    async def _advertise(self):
        try:
            addresses = lan_addresses()
            if not addresses:
                raise OSError('no usable LAN IPv4 address')
            self.service = ServiceInfo(
                SERVICE_TYPE, f'{self.instance_name}.{SERVICE_TYPE}',
                port=self.port, parsed_addresses=addresses,
                # macOS DNSServiceResolve does not complete with zeroconf's empty TXT.
                properties={'txtvers': '1'},
                server=f'bopos-{uuid.uuid4().hex}.local.')
            self.registrar = AsyncZeroconf(ip_version=IPVersion.V4Only)
            sent = await self.registrar.async_register_service(self.service, allow_name_change=True)
            self.registered = True
            await sent
        except asyncio.CancelledError:
            raise  # close() owns cancellation and releases the registrar
        except Exception as error:
            name = (self.service.name.removesuffix('.' + SERVICE_TYPE)
                    if self.service else self.instance_name)
            await self._close_mdns()
            LOG.error('OSCQuery could not advertise %s: %s', name, error)
            notice = (f'OSCQuery could not advertise {name} on the local network '
                      f'({error}). The description still works at its HTTP address on TCP port '
                      f'{self.port}, and the OSC input is unaffected.')
            notices = self.dashboard.state.data['notices']
            if notice not in notices:
                notices.append(notice)
        self.dashboard.queue_broadcast('state')

    async def close(self):
        self.bound = False
        server, self.server = self.server, None
        if server is not None:
            server.close()
        task, self.mdns_task = self.mdns_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self._close_mdns()
        if server is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), 1)

    async def _close_mdns(self):
        # Keep ownership until cleanup finishes: close() can cancel the advertising
        # task while it is already cleaning up a failed registration.
        registrar, service, registered = self.registrar, self.service, self.registered
        if registrar is None:
            return
        try:
            if registered:
                await (await registrar.async_unregister_service(service))
        except Exception:
            LOG.exception('OSCQuery mDNS unregister failed')
        finally:
            try:
                await registrar.async_close()
            except Exception:
                LOG.exception('OSCQuery mDNS cleanup failed')
        self.registrar, self.service, self.registered = None, None, False

    async def serve(self, reader, writer):
        if self.connections >= MAX_CONNECTIONS:
            writer.transport.abort()
            return
        self.connections += 1
        drop = False
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), HEAD_TIMEOUT)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                    ConnectionError):
                return
            status, body, method = self.respond(head)
            writer.write(self.message(status, body, method))
            try:  # a client that never reads must not hold its copy of the tree forever
                await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT)
            except asyncio.TimeoutError:
                drop = True
        except Exception:
            drop = True
            LOG.debug('OSCQuery connection failed', exc_info=True)
        finally:
            self.connections -= 1
            try:
                if drop:
                    writer.transport.abort()
                else:
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), WRITE_TIMEOUT)
            except Exception:
                writer.transport.abort()

    def respond(self, head):
        """(status, document, method) for the bytes of one request's head."""
        try:
            line = head.split(b'\r\n', 1)[0].decode('ascii')
            method, target, version = line.split(' ')
            if not version.startswith('HTTP/1.'):
                raise ValueError(version)
            parts = urlsplit(target)
        except (UnicodeDecodeError, ValueError):
            return 400, None, 'GET'
        if method == 'OPTIONS':
            return 204, None, method
        if method not in ('GET', 'HEAD'):
            return 405, None, method
        try:
            root, host = documents(self.dashboard)
            status, body = oscquery.answer(root, host, unquote(parts.path or '/'), unquote(parts.query))
        except Exception:
            LOG.exception('OSCQuery could not build the tree')
            return 500, None, method
        return status, body, method

    @staticmethod
    def message(status, body, method):
        payload = json.dumps(body, separators=(',', ':'), ensure_ascii=False).encode('utf-8') \
            if body is not None else b''
        headers = [f'HTTP/1.1 {status} {REASONS[status]}',
                   'Cache-Control: no-store', 'Access-Control-Allow-Origin: *',
                   'Connection: close']
        if status == 405 or method == 'OPTIONS':
            headers.append(f'Allow: {ALLOW}')
            headers.append(f'Access-Control-Allow-Methods: {ALLOW}')
        if status != 204:
            if payload:
                headers.append('Content-Type: application/json')
            headers.append(f'Content-Length: {len(payload)}')
        data = ('\r\n'.join(headers) + '\r\n\r\n').encode('ascii')
        return data if method == 'HEAD' else data + payload
