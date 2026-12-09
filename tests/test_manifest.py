"""Durable tests for the patch manifest schema and canonical identities."""

import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

import manifest  # noqa: E402
from pythonosc.osc_message_builder import OscMessageBuilder


class ManifestTests(unittest.TestCase):
    def test_dense_editor_manifest_no_edit_save_preserves_bytes(self):
        from manifest_editor_fixture import write_fixture
        with tempfile.TemporaryDirectory() as root:
            _data, _patches, _assets, destination = write_fixture(root)
            before = destination.read_bytes()
            loaded, error = manifest.load(destination.parent)
            self.assertIsNone(error)
            saved, error = manifest.write_atomic(destination.parent, loaded)
            self.assertIsNone(error)
            self.assertEqual(saved, loaded)
            self.assertEqual(destination.read_bytes(), before)
            # A real edit still replaces the destination and survives reload.
            manifest.params_of(loaded)[0]['default'] = .75
            manifest.write_atomic(destination.parent, loaded)
            self.assertNotEqual(destination.read_bytes(), before)
            self.assertEqual(manifest.params_of(manifest.load(destination.parent)[0])[0]['default'], .75)

    def test_cli_assignments_preserve_literal_shell_values(self):
        marker = self.patch / 'injected'
        for value in ("pd'; touch injected; #",
                      "space ' quote \" $HOME `false` $(false)\nsecond line"):
            with self.subTest(value=value):
                entrypoint = value + '.pd'
                (self.patch / entrypoint).touch()
                candidate = self.candidate(engine=value, entrypoint=entrypoint)
                (self.patch / manifest.MANIFEST_NAME).write_text(json.dumps(candidate))
                cli = subprocess.run(
                    [sys.executable, str(ROOT / 'python/manifest.py'), str(self.patch)],
                    check=True, capture_output=True, text=True, cwd=self.patch)
                shell = subprocess.run(
                    ['/bin/bash', '-c', cli.stdout + '\nprintf "%s\\0%s" "$ENGINE" "$ENTRYPOINT"'],
                    check=True, capture_output=True, text=True, cwd=self.patch)
                self.assertEqual(shell.stdout, value + '\0' + entrypoint)
                self.assertFalse(marker.exists())

    def test_malformed_values_reject_without_replacing_manifest(self):
        destination = self.patch / manifest.MANIFEST_NAME
        destination.write_text(json.dumps(self.candidate()))
        before = destination.read_bytes()
        candidates = [self.candidate(entrypoint='main\0.pd'),
                      self.candidate(engine='pd\0')]
        candidates.extend(self.candidate([self.declaration(kind=kind)])
                          for kind in ([], {}))
        for kind in ([], {}):
            self.assertIsNone(manifest.param_wire_type(self.declaration(kind=kind)))
        candidates.append(self.candidate([self.declaration(default=10 ** 400)]))
        candidates.append(self.candidate(events=[{'name': 'hit', 'defaults': [10 ** 400]}]))
        for candidate in candidates:
            with self.subTest(candidate=candidate):
                loaded, error = manifest.write_atomic(self.patch, candidate)
                self.assertIsNone(loaded)
                self.assertTrue(error)
                self.assertEqual(destination.read_bytes(), before)

    def test_numeric_declarations_fit_the_osc_scalar(self):
        for kind, value in (('float', 1e100), ('float', -1e100),
                            ('int', 2 ** 31), ('int', -(2 ** 31) - .5)):
            for field in ('min', 'max', 'default'):
                with self.subTest(kind=kind, value=value, field=field):
                    self.assert_invalid([self.declaration(kind=kind, **{field: value})])
        self.assert_invalid(events=[{'name': 'hit', 'defaults': [1e100]}])
        for kind, value in (('float', 3.4028234663852886e38),
                            ('float', -3.4028234663852886e38),
                            ('int', -(2 ** 31)), ('int', 2 ** 31 - 1),
                            ('int', 1.75), ('float', 1e-45)):
            loaded, error = self.validate([self.declaration(kind=kind, default=value)])
            self.assertIsNone(error)
            message = OscMessageBuilder(address='/p/gain')
            message.add_arg(math.floor(value) if kind == 'int' else float(value),
                            manifest.param_wire_type(manifest.params_of(loaded)[0]))
            self.assertTrue(message.build().dgram)

    def test_io_modules_validate_and_round_trip_without_mutating_candidate(self):
        modules = [{'name': 'tilt', 'type': 'lis3dh', 'address': '0x1A', 'optional': True}]
        candidate = self.candidate(io_modules=modules)
        saved, error = manifest.write_atomic(self.patch, candidate)
        self.assertIsNone(error)
        self.assertEqual(saved['io_modules'][0]['address'], '0x1a')
        self.assertEqual(manifest.load(self.patch)[0]['io_modules'], saved['io_modules'])
        self.assertEqual(modules[0]['address'], '0x1A')

    def test_invalid_io_modules_rejected(self):
        row = {'name': 'tilt', 'type': 'lis3dh', 'address': '0x19'}
        for value in ({}, [None], [dict(row, name='scan')], [dict(row, name='bad/name')],
                      [dict(row, type='wrong')], [dict(row, type=[])],
                      [dict(row, type={})], [dict(row, address='0x78')],
                      [dict(row, address=25)], [dict(row, optional=1)], [row, row]):
            with self.subTest(value=value):
                self.assert_invalid(io_modules=value)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bopos-manifest-")
        self.patch = Path(self.temp.name)
        (self.patch / "main.pd").touch()

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def declaration(name="gain", kind="float", path=None, **extra):
        result = {"name": name, "kind": kind, **extra}
        if path is not None:
            result["path"] = path
        return result

    def candidate(self, params=(), **extra):
        return {
            "engine": "pd",
            "entrypoint": "main.pd",
            "params": list(params),
            **extra,
        }

    def validate(self, params=(), **extra):
        return manifest.validate(self.candidate(params, **extra), self.patch)

    def assert_invalid(self, params=(), **extra):
        loaded, error = self.validate(params, **extra)
        self.assertIsNone(loaded)
        self.assertTrue(error)

    def test_flat_and_nested_identities_are_canonical(self):
        self.assertEqual(
            manifest.qualify_param(self.declaration()),
            "gain",
        )
        self.assertEqual(
            manifest.qualify_param(
                self.declaration(path=["instrument", "marimba"])
            ),
            "instrument/marimba/gain",
        )

    def test_identity_segments_and_bounds_are_enforced(self):
        for path in (
            "not-a-list",
            [""],
            ["."],
            [".."],
            ["fx/reverb"],
            ["fx reverb"],
            ["fx*"],
            ["fx%2Freverb"],
        ):
            with self.subTest(path=path):
                self.assert_invalid([self.declaration(path=path)])

        self.assert_invalid([
            self.declaration(path=[str(index) for index in range(8)])
        ])
        self.assert_invalid([
            self.declaration(path=["a" * 40] * 6, name="b" * 40)
        ])

    def test_qualified_identity_must_be_unique_but_leaf_need_not_be(self):
        first = self.declaration(path=["instrument"])
        second = self.declaration(path=["fx"])
        loaded, error = self.validate([first, second])
        self.assertIsNone(error)
        self.assertEqual(len(manifest.params_of(loaded)), 2)

        self.assert_invalid([first, dict(first)])

    def test_entrypoint_must_exist_and_stay_inside_patch(self):
        outside = self.patch.parent / f"{self.patch.name}-outside.pd"
        outside.touch()
        try:
            for entrypoint in ("missing.pd", "../outside.pd"):
                with self.subTest(entrypoint=entrypoint):
                    loaded, error = manifest.validate(
                        self.candidate(entrypoint=entrypoint), self.patch
                    )
                    self.assertIsNone(loaded)
                    self.assertTrue(error)
        finally:
            outside.unlink()

        nested = self.patch / "engine"
        nested.mkdir()
        (nested / "entry.bin").touch()
        loaded, error = manifest.validate(
            self.candidate(engine="custom", entrypoint="engine/entry.bin"),
            self.patch,
        )
        self.assertIsNone(error)
        self.assertEqual(loaded["engine"], "custom")

    def test_numeric_declarations_are_finite_and_bounded(self):
        for declaration in (
            self.declaration(min=True),
            self.declaration(default=math.nan),
            self.declaration(min=2, max=1),
            self.declaration(min=0, max=1, default=-1),
            self.declaration(min=0, max=1, default=2),
        ):
            with self.subTest(declaration=declaration):
                self.assert_invalid([declaration])

        loaded, error = self.validate([
            self.declaration(min=0, max=1, default=0.5)
        ])
        self.assertIsNone(error)
        self.assertEqual(manifest.params_of(loaded)[0]["default"], 0.5)

    def test_param_kinds_and_legacy_normalization(self):
        declarations = {
            "float": self.declaration(kind="float"),
            "int": self.declaration(kind="int"),
            "toggle": self.declaration(kind="toggle"),
            "enum": self.declaration(kind="enum", options=["dry", "wet"]),
            "text": self.declaration(kind="text"),
        }
        for kind, declaration in declarations.items():
            with self.subTest(kind=kind):
                loaded, error = self.validate([
                    declaration
                ])
                self.assertIsNone(error)
                self.assertEqual(manifest.params_of(loaded)[0]["kind"], kind)
                self.assertEqual(
                    manifest.param_wire_type(manifest.params_of(loaded)[0]),
                    manifest.PARAM_KINDS[kind],
                )

        loaded, error = self.validate([
            self.declaration(facilitator=True, group="legacy-layout")
        ])
        self.assertIsNone(error)
        self.assertTrue(manifest.params_of(loaded)[0]["dashboard"])
        self.assertNotIn("facilitator", manifest.params_of(loaded)[0])
        self.assertNotIn("group", manifest.params_of(loaded)[0])

        self.assert_invalid([
            self.declaration(dashboard=True, facilitator=False)
        ])
        self.assert_invalid([self.declaration(role="volume")])
        self.assert_invalid([self.declaration(dashboard="yes")])
        self.assert_invalid([self.declaration(kind="x")])

    def test_removed_type_and_kind_specific_fields_fail_loudly(self):
        loaded, error = self.validate([{"name": "gain", "type": "f"}])
        self.assertIsNone(loaded)
        self.assertIn("type was removed", error)

        for bound in ({"min": -1}, {"max": 2}, {"min": 0, "max": 2}):
            loaded, error = self.validate([
                self.declaration("gate", "toggle", default=0, **bound)
            ])
            self.assertIsNone(loaded)
            self.assertIn("derived for kind toggle", error)

        loaded, error = self.validate([
            self.declaration("label", "text", default=7)
        ])
        self.assertIsNone(loaded)
        self.assertEqual(error, "param label: text default must be a string")

        loaded, error = self.validate([
            self.declaration("gate", "toggle", default=.5)
        ])
        self.assertIsNone(loaded)
        self.assertEqual(error, "param gate: toggle default must be 0 or 1")

    def test_caps_and_slots_use_the_declared_schema(self):
        loaded, error = self.validate(
            caps=["screen"],
            slots=["samples"],
        )
        self.assertIsNone(error)
        self.assert_invalid(caps="screen")
        self.assert_invalid(slots=[1])

    def test_enum_options_derive_the_index_range(self):
        loaded, error = self.validate([
            self.declaration("mode", "enum", options=["dry", "hall", "plate"],
                             default=1),
        ])
        self.assertIsNone(error)
        # The wire stays an integer index, so the range is the option indices
        # and is derived rather than authored.
        self.assertEqual(manifest.params_of(loaded)[0]["min"], 0)
        self.assertEqual(manifest.params_of(loaded)[0]["max"], 2)

        # An authored range that agrees survives a save/load round trip.
        agreed, error = self.validate([
            self.declaration("mode", "enum", options=["a", "b"], min=0, max=1),
        ])
        self.assertIsNone(error)
        self.assertEqual(manifest.params_of(agreed)[0]["max"], 1)

        self.assert_invalid([self.declaration("mode", "float", options=["a", "b"])])
        self.assert_invalid([self.declaration("mode", "enum", options=["only"])])
        self.assert_invalid([self.declaration("mode", "enum", options=["a", "a"])])
        self.assert_invalid([self.declaration("mode", "enum", options=["a", "b\n"])])
        self.assert_invalid([
            self.declaration("mode", "enum", options=["a", "b"], max=7)])
        self.assert_invalid([
            self.declaration("mode", "enum", options=["a", "b"], default=.5)])

    def test_event_declarations_are_validated_beside_the_params(self):
        fields = [dict(name="folder", kind="text"),
                  dict(name="gain", kind="float", min=0, max=1, default=1,
                       optional=True)]
        candidate = self.candidate(events=[dict(name="play", fields=fields),
                                           dict(name="snap")])
        loaded, error = manifest.validate(candidate, self.patch)
        self.assertIsNone(error)
        self.assertEqual(manifest.events_of(loaded)[1]["fields"], [])
        self.assertFalse(manifest.events_of(loaded)[0]["fields"][0]["optional"])
        self.assertNotIn("optional", fields[0])
        bad_fields = [
            fields[::-1], fields + [fields[0]],
            [dict(name="x", kind="text", optional=True)],
            [dict(name="x", kind="text", default="has space")],
            [dict(name="x", kind="int", default=2**24+1)],
            [dict(name="x", kind="int", default=1.5)],
            [dict(name="x", kind="toggle", default=2)],
            [dict(name="x", kind="enum", options=["a", "b"], default=2)],
            [dict(name="x", kind="float", optional=1)],
            [dict(name="x", kind="float", path=[])],
            [dict(name="x", kind="text", default="")],
            "bad", [None],
        ]
        for fields in bad_fields:
            with self.subTest(fields=fields):
                self.assert_invalid(events=[dict(name="play", fields=fields)])
        for key in ("arity", "defaults"):
            self.assert_invalid(events=[dict(name="play", **{key: None})])
        fields = [dict(name=f"x{i}", kind="float") for i in range(16)]
        self.assertIsNone(self.validate(events=[dict(name="play", fields=fields)])[1])
        self.assert_invalid(events=[dict(name="play", fields=fields+[dict(name="extra", kind="text")])])
        self.assert_invalid(events=[{"name": "note"}, {"name": "note"}])
        self.assert_invalid(events=[{"name": "bad name"}])
        self.assert_invalid(events="note")

    def test_description_is_one_short_line_on_params_and_events(self):
        loaded, error = self.validate(
            [dict(name="gain", kind="float", description="Output level")],
            events=[dict(name="snap", description="A short click", fields=[
                dict(name="amount", kind="float", description="How hard")])])
        self.assertIsNone(error)
        self.assertEqual(manifest.params_of(loaded)[0]["description"], "Output level")
        self.assertEqual(manifest.events_of(loaded)[0]["description"], "A short click")
        self.assertEqual(manifest.events_of(loaded)[0]["fields"][0]["description"], "How hard")
        self.assertIsNone(self.validate([dict(name="x", kind="float",
                                              description="a" * manifest.MAX_DESCRIPTION_CHARS)])[1])
        for bad in ("", "two\nlines", "tab\there", "a\u2028b", "a\u2029b", "a\x85b", "a\x0bb", "a\x7fb", "a" * (manifest.MAX_DESCRIPTION_CHARS + 1), 5, ["x"]):
            with self.subTest(description=bad):
                self.assert_invalid([dict(name="x", kind="float", description=bad)])
                self.assert_invalid(events=[dict(name="x", description=bad)])
                self.assert_invalid(events=[dict(name="x", fields=[
                    dict(name="amount", kind="float", description=bad)])])

    def test_event_field_coercion_preserves_declared_tags_and_ranges(self):
        for field, value, expected in [
                (dict(kind="float", min=0, max=1), 1, 1.0),
                (dict(kind="int"), 4.0, 4),
                (dict(kind="text"), "folder/file", "folder/file"),
                (dict(kind="toggle", min=0, max=1), 0, 0),
                (dict(kind="enum", min=0, max=1), 1, 1)]:
            result = manifest.coerce_event_field(field, value)
            self.assertEqual(result, expected)
            self.assertIs(type(result), type(expected))
        for field, value in [(dict(kind="float", max=1), 2),
                             (dict(kind="int"), 1.2),
                             (dict(kind="text"), 1),
                             (dict(kind="text"), "with space")]:
            with self.assertRaises(ValueError):
                manifest.coerce_event_field(field, value)

    def test_atomic_write_normalizes_without_mutating_the_candidate(self):
        candidate = self.candidate([
            self.declaration(facilitator=True, group="legacy-layout")
        ])
        original = json.loads(json.dumps(candidate))

        written, error = manifest.write_atomic(self.patch, candidate)

        self.assertIsNone(error)
        self.assertEqual(candidate, original)
        self.assertEqual(
            json.loads((self.patch / manifest.MANIFEST_NAME).read_text()),
            written,
        )
        self.assertTrue(manifest.params_of(written)[0]["dashboard"])
        self.assertNotIn("facilitator", manifest.params_of(written)[0])
        self.assertNotIn("group", manifest.params_of(written)[0])

    def test_toggle_manifest_survives_atomic_write_and_reload(self):
        candidate = self.candidate([
            self.declaration("gate", "toggle", default=1)
        ])

        written, error = manifest.write_atomic(self.patch, candidate)
        self.assertIsNone(error)
        self.assertEqual(
            (manifest.params_of(written)[0]["min"], manifest.params_of(written)[0]["max"]),
            (0, 1),
        )

        reloaded, error = manifest.load(self.patch)
        self.assertIsNone(error)
        self.assertEqual(reloaded, written)


if __name__ == "__main__":
    unittest.main()
