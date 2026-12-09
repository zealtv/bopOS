"""The manifest editor retains metadata it doesn't offer for editing."""
import json
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'dashboard'), str(ROOT / 'python'), str(ROOT)]
from server import Dashboard
from python import manifest


class ManifestEditorSerializationTests(unittest.TestCase):
    def test_event_metadata_survives_an_edited_save(self):
        script = r'''
const fs = require('fs'), vm = require('vm');
global.window = {ControlSurface:{create:() => ({})}};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
const original = {name:'play', path:['voice'], kind:'event', fields:[
  {name:'level', kind:'float', min:0, max:1, default:0.5, optional:true, description:'How hard', extra:{unit:'linear'}}
], dashboard:true, description:'Retained from a hand-written manifest', extra:{version:2}};
const draft = structuredClone(original);
draft.name = 'start';
const saved = manifestControlsForSave([draft])[0];
console.log(JSON.stringify({original, saved}));
'''
        result = subprocess.run(['node', '-e', script,
                                 str(ROOT / 'dashboard/static/js/dashboard-patches.js')],
                                check=True, text=True, capture_output=True)
        values = json.loads(result.stdout)
        expected = dict(values['original'], name='start')
        self.assertEqual(values['saved'], expected)
        self.assertEqual(values['original']['name'], 'play')


class ManifestEditorSaveTests(unittest.IsolatedAsyncioTestCase):
    async def test_editor_save_preserves_bytes_but_writes_semantic_edits(self):
        # Real-shaped omissions, independently and together, in both file forms.
        script = r'''
const fs = require('fs'), vm = require('vm');
global.window = {ControlSurface:{create:() => ({})}};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
const source = JSON.parse(fs.readFileSync(0, 'utf8'));
console.log(JSON.stringify({controls: manifestControlsForSave(source.controls),
  io_modules: source.io_modules || []}));
'''
        with tempfile.TemporaryDirectory() as temp:
            patch = Path(temp) / 'example'
            patch.mkdir()
            (patch / 'main.bin').touch()
            destination = patch / manifest.MANIFEST_NAME
            dash = Dashboard.__new__(Dashboard)
            dash.patches_dir = temp
            dash.editor_input = SimpleNamespace(source='device')
            dash.broadcast = AsyncMock()
            dash.catalog = AsyncMock(return_value={})
            dash.ws_error = AsyncMock()
            ws = SimpleNamespace(send_json=AsyncMock())
            for form in ('legacy', 'controls'):
                for omission in ('io_modules', 'dashboard', 'path', 'all'):
                    with self.subTest(form=form, omission=omission):
                        param = {'name': 'gain', 'kind': 'float', 'default': .5}
                        event = {'name': 'hit', 'dashboard': False}
                        body = {'engine': 'test', 'entrypoint': 'main.bin', 'io_modules': []}
                        if omission in ('io_modules', 'all'):
                            del body['io_modules']
                        if omission in ('dashboard', 'all'):
                            del event['dashboard']
                        if omission in ('path', 'all'):
                            param['path'] = []
                            event['path'] = []
                        if form == 'legacy':
                            body.update(events=[event], params=[param])
                        else:
                            body['controls'] = [dict(event, kind='event'), param]
                        before = (json.dumps(body, separators=(',', ':')) + '  \n').encode()
                        destination.write_bytes(before)
                        loaded, error = manifest.load(patch)
                        self.assertIsNone(error)
                        result = subprocess.run(
                            ['node', '-e', script, str(ROOT / 'dashboard/static/js/dashboard-patches.js')],
                            input=json.dumps(loaded), text=True, capture_output=True, check=True)
                        payload = dict(json.loads(result.stdout), patch='example')
                        dash.state = SimpleNamespace(data={
                            'editor': {'patch': 'example'}, 'supervisor': {'mode': 'edit'}})
                        await dash.save_patch_manifest(payload, ws)
                        dash.ws_error.assert_not_called()
                        self.assertEqual(destination.read_bytes(), before)
                        # Comparison defaults must not hide a real event visibility change.
                        payload['controls'][0]['dashboard'] = True
                        await dash.save_patch_manifest(payload, ws)
                        dash.ws_error.assert_not_called()
                        saved = json.loads(destination.read_text())
                        self.assertTrue(saved['controls'][0]['dashboard'])
                        self.assertNotIn('params', saved)
                        self.assertNotIn('events', saved)
