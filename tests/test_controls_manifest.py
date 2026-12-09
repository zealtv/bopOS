"""Ordered manifest controls stay canonical across authoring and readers."""
import json
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'python')]
import manifest


class ControlsManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch = Path(self.tmp.name)
        (self.patch / 'main.pd').touch()
        self.destination = self.patch / manifest.MANIFEST_NAME
        self.param = {'name': 'gain', 'kind': 'float', 'default': .5}
        self.event = {'name': 'hit', 'kind': 'event', 'fields': []}

    def test_cross_plane_identity_is_refused_in_both_manifest_forms(self):
        param = dict(self.param, path=['voice'])
        event = dict(self.event, name='gain', path=['voice'])
        for body in ({'controls': [param, event]},
                     {'controls': [event, param]},
                     {'params': [param], 'events': [{k: v for k, v in event.items() if k != 'kind'}]}):
            loaded, error = manifest.validate(dict(entrypoint='main.pd', **body), self.patch)
            self.assertIsNone(loaded)
            self.assertEqual(error, "identity 'voice/gain' is declared as both a parameter and an event")

    def test_reserved_first_segment_is_refused_for_parameters_and_events(self):
        for word in ('os', 'io', 'sync', 'e', 'p'):
            for control in (self.param, self.event):
                for row in (dict(control, name=word), dict(control, path=[word])):
                    for body in ({'controls': [row]},
                                 {('events' if row['kind'] == 'event' else 'params'):
                                  [{k: v for k, v in row.items() if k != 'kind'}]
                                  if row['kind'] == 'event' else [row]}):
                        loaded, error = manifest.validate(dict(entrypoint='main.pd', **body), self.patch)
                        self.assertIsNone(loaded)
                        identity = manifest.qualify_param(row)
                        self.assertEqual(error, f"identity {identity!r} starts with reserved segment {word!r}")

        # Reserved words are legal below the first segment and as event fields.
        controls = [dict(self.param, path=['voice', 'os']),
                    dict(self.event, fields=[{'name': 'sync', 'kind': 'int'}])]
        loaded, error = manifest.validate(dict(entrypoint='main.pd', controls=controls), self.patch)
        self.assertIsNone(error)
        self.assertIsNotNone(loaded)

    def test_both_forms_load_to_one_canonical_model(self):
        controls = [self.event, self.param]
        for body in ({'controls': controls},
                     {'events': [{'name': 'hit'}], 'params': [self.param]}):
            with self.subTest(body=body):
                self.destination.write_text(json.dumps(dict(entrypoint='main.pd', **body)))
                loaded, error = manifest.load(self.patch)
                self.assertIsNone(error)
                self.assertEqual(loaded['controls'], controls)
                self.assertNotIn('params', loaded)
                self.assertNotIn('events', loaded)
                self.assertEqual(manifest.params_of(loaded), [self.param])
                self.assertEqual(manifest.events_of(loaded), [{'name': 'hit', 'fields': []}])

    def test_changed_legacy_save_writes_controls_only(self):
        self.destination.write_text(json.dumps({'entrypoint': 'main.pd', 'params': [self.param]}))
        loaded, _ = manifest.load(self.patch)
        loaded['controls'][0]['default'] = .75
        saved, error = manifest.write_atomic(self.patch, loaded)
        self.assertIsNone(error)
        self.assertEqual(json.loads(self.destination.read_text()), saved)
        self.assertNotIn('params', saved)
        self.assertEqual(saved['controls'][0]['default'], .75)

    def test_unchanged_save_preserves_bytes_across_forms(self):
        event = dict(self.event, description='Fire', vendor={'tag': 'kept'})
        legacy_event = {k: v for k, v in event.items() if k != 'kind'}
        for body in ({'params': [self.param], 'events': [legacy_event]},
                     {'controls': [event, self.param]}):
            with self.subTest(body=body):
                before = (json.dumps(dict(entrypoint='main.pd', **body), separators=(',', ':')) + '  \n').encode()
                self.destination.write_bytes(before)
                loaded, error = manifest.load(self.patch)
                self.assertIsNone(error)
                saved, error = manifest.write_atomic(self.patch, loaded)
                self.assertIsNone(error)
                self.assertEqual(saved, loaded)
                self.assertEqual(self.destination.read_bytes(), before)
                other = dict(entrypoint='main.pd', controls=[event, self.param])
                _, error = manifest.write_atomic(self.patch, other)
                self.assertIsNone(error)
                self.assertEqual(self.destination.read_bytes(), before)

    def test_interleaved_order_survives_validation_and_save(self):
        controls = [self.param, self.event, {'name': 'enabled', 'kind': 'toggle', 'default': 1}]
        saved, error = manifest.write_atomic(self.patch, dict(entrypoint='main.pd', controls=controls))
        self.assertIsNone(error)
        again, error = manifest.write_atomic(self.patch, saved)
        self.assertIsNone(error)
        loaded, error = manifest.load(self.patch)
        self.assertIsNone(error)
        self.assertEqual([c['name'] for c in loaded['controls']], ['gain', 'hit', 'enabled'])
        self.assertEqual(again, saved)

    def test_raw_controls_feed_reference_and_translation(self):
        sys.path.insert(0, str(ROOT / 'dashboard'))
        import osc_input
        raw = {'controls': [self.param, self.event]}
        reference = osc_input.reference(raw, {})
        self.assertEqual(reference['order'], [['p', 'gain'], ['e', 'hit']])
        self.assertEqual([p['identity'] for p in reference['params']], ['gain'])
        self.assertEqual([e['identity'] for e in reference['events']], ['hit'])
        for address, args in [('/all/gain', [.75]), ('/all/hit', [])]:
            translated, error = osc_input.translate(address, args, raw, {}, 0, 0)
            self.assertIsNone(error)
            self.assertIsNotNone(translated)

    def test_raw_device_controls_feed_bridge_replay_and_simulator(self):
        sys.path[:0] = [str(ROOT / 'dashboard'), str(ROOT / 'tools')]
        import osc_bridge
        import simfleet
        raw = json.dumps({'controls': [self.param, self.event]})
        bridge = object.__new__(osc_bridge.OSCBridge)
        device = {'uid': 'test-node'}
        bridge._device_for_reply = Mock(return_value=device)
        bridge._replay_declared_params = Mock()
        bridge._handle_params([raw], '192.0.2.1')
        self.assertEqual(device['declared'], [self.param])
        bridge._replay_declared_params.assert_called_once_with(
            device, [self.param], [], '192.0.2.1')
        self.assertEqual(simfleet.manifest_declarations(raw), {'gain': self.param})
        self.destination.write_text(json.dumps(dict(entrypoint='main.pd', controls=[self.param, self.event])))
        text, identities = simfleet.load_manifest(str(self.destination))
        self.assertEqual(text, self.destination.read_text())
        self.assertEqual(identities, {'gain'})

    def test_node_parameter_and_event_lookup_use_controls(self):
        import bopos
        self.destination.write_text(json.dumps(dict(entrypoint='main.pd', controls=[self.param, self.event])))
        with patch.object(bopos, 'active_patch_path', return_value=str(self.patch)):
            self.assertEqual(bopos.declared_param('gain'), self.param)
            self.assertIsNone(bopos.declared_param('hit'))
        loaded, _ = manifest.load(self.patch)
        self.assertEqual(manifest.declared_event(loaded, 'hit'), {'name': 'hit', 'fields': []})


if __name__ == '__main__':
    unittest.main()
