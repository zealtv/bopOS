"""A websocket for any path but /ws is refused cleanly, and its path is logged."""
import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dashboard'))
from fastapi import FastAPI, WebSocket
from fastapi.staticfiles import StaticFiles
import server


def handshake(app, path):
    """Run one websocket handshake through the ASGI app; return what it sent."""
    sent, inbox = [], [{'type': 'websocket.connect'}]

    async def receive():
        return inbox.pop(0) if inbox else {'type': 'websocket.disconnect', 'code': 1000}

    async def send(message):
        sent.append(message)

    scope = {'type': 'websocket', 'path': path, 'raw_path': path.encode(), 'root_path': '',
             'query_string': b'', 'headers': [(b'host', b'dash'), (b'user-agent', b'iPhone test')],
             'client': ('192.0.2.7', 5000), 'server': ('dash', 5580), 'subprotocols': [],
             'scheme': 'ws', 'asgi': {'version': '3.0'}}
    asyncio.run(app(scope, receive, send))
    return sent


class StrayWebsocketTests(unittest.TestCase):
    def setUp(self):
        self.static = tempfile.TemporaryDirectory()
        self.app = FastAPI()

        @self.app.websocket('/ws')
        async def ws_route(ws: WebSocket):
            await ws.accept()
            await ws.close()

        server.refuse_stray_websockets(self.app)
        self.app.mount('/', StaticFiles(directory=self.static.name, html=True), name='static')

    def tearDown(self):
        self.static.cleanup()

    def test_a_stray_path_is_closed_with_its_path_logged(self):
        for path in ('/', '/ws/', '/socket', '/assets/x'):
            with self.subTest(path=path), self.assertLogs('bopos.dashboard', 'WARNING') as logs:
                sent = handshake(self.app, path)
                self.assertEqual(sent[0]['type'], 'websocket.close')
                self.assertEqual(sent[0]['code'], 1008)
                self.assertIn(f'websocket to {path} from 192.0.2.7:5000', logs.output[0])
                self.assertIn('iPhone test', logs.output[0])

    def test_ws_itself_is_still_accepted(self):
        sent = handshake(self.app, '/ws')
        self.assertEqual(sent[0]['type'], 'websocket.accept')


if __name__ == '__main__':
    unittest.main()
