"""The OSCQuery tree builder and its request answers (contract §4.3). No sockets."""
import copy
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dashboard'))
import live_params
import oscquery
import osc_input
from osc_bridge import OSCBridge
from python import manifest as schema
from state import InstallationState
import oscquery_lint as lint

# One of everything: each parameter kind, a nested identity, a control that is
# also a parent (voice), a one-sided range, a zero-field event, optional and
# text fields, an unbounded int field, and two descriptions.
PATCH = {
    'engine': 'pd', 'entrypoint': 'main.pd',
    'controls': [
        {'name': 'gain', 'kind': 'float', 'min': 0, 'max': 1, 'default': 0.8,
         'description': 'Output level of this Seat'},
        {'name': 'voice', 'kind': 'toggle', 'default': 1},
        {'name': 'cutoff', 'path': ['voice'], 'kind': 'float', 'min': 20, 'max': 12000, 'default': 800},
        {'name': 'wave', 'path': ['voice'], 'kind': 'enum', 'options': ['sine', 'saw', 'noise'], 'default': 0},
        {'name': 'steps', 'kind': 'int', 'min': 1, 'max': 16, 'default': 8},
        {'name': 'rate', 'kind': 'float', 'min': 0, 'default': 1},
        {'name': 'label', 'kind': 'text', 'default': 'hello'},
        {'name': 'snap', 'kind': 'event', 'fields': [], 'description': 'A short click'},
        {'name': 'note', 'kind': 'event', 'fields': [
            {'name': 'pitch', 'kind': 'int', 'min': 0, 'max': 127},
            {'name': 'velocity', 'kind': 'float', 'min': 0, 'max': 1, 'optional': True, 'default': 0.8,
             'description': 'How hard the note strikes.'}]},
        {'name': 'say', 'kind': 'event', 'fields': [
            {'name': 'text', 'kind': 'text'}, {'name': 'times', 'kind': 'int'},
            {'name': 'voice', 'kind': 'enum', 'options': ['low', 'high'], 'optional': True, 'default': 0}]},
    ],
}
GROUPS = {'1': {'id': 1, 'name': 'strings'}, '2': {'id': 2, 'name': 'brass'}}


def seats():
    return [
        {'id': 0, 'name': 'door', 'groups': [1], 'params': {'gain': 0.5, 'voice': 0}},
        {'id': 1, 'name': '', 'groups': [1], 'params': {'gain': 0.5, 'voice/wave': 2}},
        {'id': 2, 'name': 'stairs', 'groups': [2], 'params': {'gain': 0.25}},
    ]


def reference(patch=PATCH, groups=GROUPS):
    manifest, error = schema.validate(patch, '/nowhere/sample', require_entrypoint=False)
    assert error is None, error
    return osc_input.reference(manifest, groups)


def build(**overrides):
    args = dict(reference=reference(), seats=seats(), mode='Live', patch='sample',
                master=0.9, muted=False, lead_ms=500)
    args.update(overrides)
    return oscquery.tree(**args)


def node(root, path):
    found = oscquery.find(root, path)
    assert found is not None, path
    return found


def value(root, path):
    return node(root, path).get('VALUE')


class TreeShapeTests(unittest.TestCase):
    def test_the_tree_passes_the_lint_and_every_target_has_one_shape(self):
        counts = lint.lint(build())
        self.assertEqual(counts['targets'], 6)  # all, 2 groups, 3 Seats
        self.assertEqual(list(build()['CONTENTS']),
                         ['bop', 'point', 'all', 'strings', 'brass', '0', '1', '2'])

    def test_the_tree_survives_json_and_has_no_duplicate_keys(self):
        text = json.dumps(build())
        lint.lint(lint.loads(text))

    def test_controls_follow_manifest_order_without_plane_containers(self):
        contents = node(build(), '/all')['CONTENTS']
        self.assertEqual(list(contents), ['gain', 'voice', 'steps', 'rate', 'label',
                                          'snap', 'note', 'say'])
        self.assertEqual(contents['voice']['TYPE'], 'i')
        self.assertEqual(list(contents['voice']['CONTENTS']), ['cutoff', 'wave'])
        self.assertIsNone(oscquery.find(build(), '/all/p'))
        self.assertIsNone(oscquery.find(build(), '/all/e'))

    def test_mixed_plane_parents_and_children_keep_both_faces_in_either_order(self):
        controls = [{'name': 'voice', 'kind': 'event', 'fields': []},
                    {'path': ['voice'], 'name': 'gain', 'kind': 'float'},
                    {'path': ['voice'], 'name': 'snap', 'kind': 'event', 'fields': []},
                    {'name': 'level', 'kind': 'float'},
                    {'path': ['level'], 'name': 'hit', 'kind': 'event', 'fields': []}]
        for rows in (controls, list(reversed(controls))):
            root = build(reference=reference(dict(engine='pd', entrypoint='main.pd', controls=rows)))
            lint.lint(root)
            self.assertEqual(node(root, '/all/voice')['TYPE'], '')
            self.assertEqual(node(root, '/all/voice/gain')['TYPE'], 'f')
            self.assertEqual(node(root, '/all/voice/snap')['TYPE'], '')
            self.assertEqual(node(root, '/all/level')['TYPE'], 'f')
            self.assertEqual(node(root, '/all/level/hit')['TYPE'], '')

    def test_types_are_contract_fixed(self):
        root = build()
        types = {name: node(root, '/all/' + name)['TYPE']
                 for name in ('gain', 'steps', 'voice', 'voice/wave', 'label')}
        self.assertEqual(types, {'gain': 'f', 'steps': 'i', 'voice': 'i', 'voice/wave': 'i', 'label': 's'})
        self.assertEqual([o['TYPE'] for o in node(root, '/all/gain')['OVERLOADS']],
                         ['ff', 'fff', 's', 'ssfff'])
        self.assertEqual([o['TYPE'] for o in node(root, '/all/steps')['OVERLOADS']],
                         ['if', 'iif', 's', 'ssiif'])
        for name in ('voice', 'voice/wave', 'label'):
            self.assertNotIn('OVERLOADS', node(root, '/all/' + name))
        self.assertTrue(all(o['ACCESS'] == 2 for o in node(root, '/all/gain')['OVERLOADS']))
        self.assertEqual({path: (node(root, path)['TYPE'], node(root, path)['ACCESS'])
                          for path in ('/all/snap', '/all/note', '/all/say')},
                         {'/all/snap': ('', 2), '/all/note': ('if', 2), '/all/say': ('sif'.replace('f', 'i'), 2)})
        self.assertEqual(node(root, '/bop/master')['TYPE'], 'f')
        self.assertEqual([node(root, p)['TYPE'] for p in ('/bop/mute', '/bop/lead', '/point', '/point/clear')],
                         ['i', 'i', 'ifffi', 'i'])

    def test_every_argument_is_named_per_type_tag(self):
        root = build()
        names = lambda path: node(root, path).get('ARGUMENT_NAMES')
        for name in ('gain', 'steps', 'voice', 'voice/wave', 'label'):
            self.assertEqual(names('/all/' + name), ['value'])
        gestures = [['to', 'duration_ms'], ['from', 'to', 'duration_ms'], ['command'],
                    ['command', 'shape', 'min', 'max', 'period_ms']]
        for name in ('gain', 'steps'):  # each overload names its own tags; nothing is inherited
            self.assertEqual([o['ARGUMENT_NAMES'] for o in node(root, '/all/' + name)['OVERLOADS']],
                             gestures)
        self.assertEqual(names('/all/note'), ['pitch', 'velocity'])
        self.assertEqual(names('/all/say'), ['text', 'times', 'voice'])
        self.assertIsNone(names('/all/snap'))  # no fields, an empty TYPE, nothing to name
        self.assertEqual(names('/2/note'), ['pitch', 'velocity'])
        self.assertEqual({path: names(path) for path in
                          ('/bop/master', '/bop/mute', '/bop/lead', '/point', '/point/clear')},
                         {'/bop/master': ['level'], '/bop/mute': ['muted'], '/bop/lead': ['lead_ms'],
                          '/point': ['id', 'x', 'y', 'radius', 'falloff'], '/point/clear': ['id']})
        self.assertEqual(node(root, '/bop/master')['OVERLOADS'][0]['ARGUMENT_NAMES'],
                         ['level', 'duration_ms'])

    def test_ranges_are_the_manifests_exactly(self):
        root = build()
        self.assertEqual(node(root, '/all/gain')['RANGE'], [{'MIN': 0, 'MAX': 1}])
        self.assertEqual(node(root, '/all/rate')['RANGE'], [{'MIN': 0}])
        self.assertEqual(node(root, '/all/voice')['RANGE'], [{'MIN': 0, 'MAX': 1}])
        self.assertEqual(node(root, '/all/voice/wave')['RANGE'], [{'VALS': [0, 1, 2]}])
        self.assertNotIn('RANGE', node(root, '/all/label'))
        # The input rejects an event integer beyond 2^24, so an unbounded int field says so.
        self.assertEqual(node(root, '/all/say')['RANGE'],
                         [None, {'MIN': -2 ** 24, 'MAX': 2 ** 24}, {'VALS': [0, 1]}])
        self.assertEqual(node(root, '/point')['RANGE'][4], {'VALS': [0, 1, 2]})

    def test_descriptions_use_the_manifests_sentence_then_generated_facts(self):
        root = build()
        self.assertIn('velocity (float 0 to 1, optional, default 0.8): How hard the note strikes.',
                      node(root, '/all/note')['DESCRIPTION'])
        self.assertNotIn('strikes..', node(root, '/all/note')['DESCRIPTION'])
        self.assertGreater(lint.lint(root)['methods'], 0)
        self.assertTrue(node(root, '/all/gain')['DESCRIPTION'].startswith(
            'Output level of this Seat, on every Seat (float 0 to 1).'))
        self.assertTrue(node(root, '/all/steps')['DESCRIPTION'].startswith(
            'steps, on every Seat (int 1 to 16).'))
        self.assertIn('choice: 0 sine, 1 saw, 2 noise', node(root, '/all/voice/wave')['DESCRIPTION'])
        self.assertIn('Text is 1 to 255 printable ASCII characters', node(root, '/all/say')['DESCRIPTION'])
        self.assertIn('Seats: 0, 1', node(root, '/strings')['DESCRIPTION'])
        self.assertIn('(also g1)', node(root, '/strings')['DESCRIPTION'])
        self.assertEqual(node(root, '/1')['DESCRIPTION'], 'Seat 1')
        self.assertEqual(node(root, '/0')['DESCRIPTION'], 'Seat 0 (door)')
        self.assertIn('fires after the event lead', node(root, '/2/snap')['DESCRIPTION'])
        self.assertIn('the Seats fire it together', node(root, '/all/snap')['DESCRIPTION'])

    def test_root_description_names_the_mode_patch_and_counts(self):
        root = build()
        self.assertIn('Now: Live, patch sample, 3 Seats, 2 groups.', root['DESCRIPTION'])
        self.assertNotIn('Patch Edit only', root['DESCRIPTION'])
        edit = build(mode='Patch Edit', patch='draft', editor={})
        self.assertIn('Now: Patch Edit, patch draft', edit['DESCRIPTION'])
        self.assertIn('In Patch Edit only all and 0 reach the audition engine.', edit['DESCRIPTION'])
        one = build(seats=seats()[:1], reference=reference(groups={'1': GROUPS['1']}))
        self.assertIn('1 Seat, 1 group.', one['DESCRIPTION'])

    def test_targets_are_the_same_in_every_mode(self):
        live, sim = build(), build(mode='Simulation')
        edit = build(mode='Patch Edit', editor={})
        self.assertEqual(list(live['CONTENTS']), list(edit['CONTENTS']))
        self.assertEqual(list(live['CONTENTS']), list(sim['CONTENTS']))
        names = lambda root, path: list(node(root, path)['CONTENTS'])
        self.assertEqual(names(live, '/0'), names(edit, '/0'))
        # Live and Simulation differ only in the words of the root.
        sim['DESCRIPTION'] = live['DESCRIPTION']
        self.assertEqual(live, sim)

    def test_no_manifest_lists_targets_with_nothing_under_them(self):
        root = build(reference=osc_input.reference(None, GROUPS), patch=None)
        self.assertIn('no patch', root['DESCRIPTION'])
        self.assertEqual(list(root['CONTENTS']), ['bop', 'point', 'all', 'strings', 'brass', '0', '1', '2'])
        self.assertEqual(node(root, '/all')['CONTENTS'], {})
        lint.lint(root)

    def test_a_patch_with_no_events_has_no_event_plane(self):
        patch = {'engine': 'pd', 'entrypoint': 'main.pd',
                 'controls': [{'name': 'gain', 'kind': 'float'}]}
        root = build(reference=reference(patch))
        self.assertEqual(list(node(root, '/all')['CONTENTS']), ['gain'])
        lint.lint(root)

    def test_groups_and_seats_follow_state(self):
        groups = {'1': GROUPS['1']}
        root = build(reference=reference(groups=groups), seats=seats()[:2])
        self.assertEqual(list(root['CONTENTS']), ['bop', 'point', 'all', 'strings', '0', '1'])
        renamed = build(reference=reference(groups={'1': {'id': 1, 'name': 'cello'}}))
        self.assertIn('/cello/gain', json.dumps(renamed))
        self.assertNotIn('/strings/', json.dumps(renamed))

    def test_a_tree_for_many_targets_stays_one_shape(self):
        many = [{'id': i, 'name': '', 'groups': [1 + i % 2], 'params': {}} for i in range(50)]
        lint.lint(build(seats=many))


class ValueTests(unittest.TestCase):
    def test_a_seat_shows_its_stored_value_or_the_default(self):
        root = build()
        self.assertEqual(value(root, '/0/gain'), [0.5])
        self.assertEqual(value(root, '/2/gain'), [0.25])
        self.assertEqual(value(root, '/0/steps'), [8])  # none stored: the declared default
        self.assertEqual(value(root, '/1/voice/wave'), [2])
        self.assertEqual(value(root, '/0/voice'), [0])
        self.assertEqual(value(root, '/0/label'), ['hello'])  # a text default is a value too

    def test_all_and_groups_show_a_value_only_when_every_member_agrees(self):
        root = build()
        self.assertEqual(value(root, '/strings/gain'), [0.5])  # Seats 0 and 1 agree
        self.assertIsNone(value(root, '/all/gain'))  # 0.5, 0.5 and 0.25
        self.assertIsNone(value(root, '/strings/voice'))  # Seat 0 holds 0, Seat 1 the default 1
        self.assertEqual(value(root, '/all/rate'), [1])  # every Seat holds the default
        self.assertEqual(value(root, '/brass/gain'), [0.25])
        # A parameter without a VALUE is still a parameter: ACCESS 3, OVERLOADS and all.
        self.assertEqual(node(root, '/all/gain')['ACCESS'], 3)
        self.assertIn('OVERLOADS', node(root, '/all/gain'))

    def test_a_group_with_no_members_and_a_parameter_with_no_default_have_none(self):
        empty = build(seats=[{'id': 9, 'name': '', 'groups': [], 'params': {}}])
        self.assertIsNone(value(empty, '/strings/gain'))
        patch = {'engine': 'pd', 'entrypoint': 'main.pd',
                 'controls': [{'name': 'free', 'kind': 'float'}]}
        root = build(reference=reference(patch))
        self.assertIsNone(value(root, '/0/free'))
        self.assertEqual(value(build(reference=reference(patch), seats=[
            {'id': 0, 'name': '', 'groups': [], 'params': {'free': 3.5}}]), '/0/free'), [3.5])

    def test_an_unknown_marker_a_generator_and_an_out_of_range_value_publish_none(self):
        marked = seats()
        marked[0]['params']['gain'] = live_params.UNKNOWN
        self.assertIsNone(value(build(seats=marked), '/0/gain'))
        self.assertIsNone(value(build(driven={(0, 'gain')}), '/0/gain'))
        self.assertEqual(value(build(driven={(0, 'gain')}), '/1/gain'), [0.5])
        self.assertIsNone(value(build(driven={(0, 'gain')}), '/strings/gain'))
        for bad in (5, -1):
            wild = seats()
            wild[0]['params']['gain'] = bad
            self.assertIsNone(value(build(seats=wild), '/0/gain'))
            lint.lint(build(seats=wild))
        wild = seats()
        wild[0]['params']['voice/wave'] = 7  # no such option
        self.assertIsNone(value(build(seats=wild), '/0/voice/wave'))

    def test_values_are_canonical_for_the_wire(self):
        loose = seats()
        loose[0]['params'].update({'gain': 0.123456789, 'steps': 7.9})
        root = build(seats=loose)
        self.assertEqual(value(root, '/0/gain'), [0.123457])
        self.assertEqual(value(root, '/0/steps'), [7])
        self.assertEqual(value(build(master=0.33333333), '/bop/master'), [0.333333])

    def test_commands_carry_the_dashboards_values(self):
        root = build(master=0.25, muted=True, lead_ms=750)
        self.assertEqual([value(root, '/bop/master'), value(root, '/bop/mute'), value(root, '/bop/lead')],
                         [[0.25], [1], [750]])
        self.assertNotIn('VALUE', node(root, '/point'))

    def test_patch_edit_shows_the_editors_values_on_all_and_zero_only(self):
        edit = build(mode='Patch Edit', editor={'gain': 0.3})
        self.assertEqual(value(edit, '/all/gain'), [0.3])
        self.assertEqual(value(edit, '/0/gain'), [0.3])
        self.assertEqual(value(edit, '/all/steps'), [8])  # the declared default
        for path in ('/1/gain', '/2/gain', '/strings/gain', '/brass/gain', '/strings/steps'):
            self.assertNotIn('VALUE', node(edit, path), path)
        driven = build(mode='Patch Edit', editor={'gain': 0.3}, driven={('editor', 'gain')})
        self.assertIsNone(value(driven, '/all/gain'))
        lint.lint(edit)


class RealBridgeTests(unittest.TestCase):
    """VALUE against how the bridge stores a value while a gesture runs."""

    def setUp(self):
        self.seat = {'id': 0, 'name': '', 'groups': [], 'params': {}}
        self.state = SimpleNamespace(
            data={'groups': {}}, seats={'0': self.seat}, devices={},
            save_debounced=Mock(), clean_group_id=InstallationState.clean_group_id)
        self.bridge = OSCBridge(self.state, Mock(), 0, 0, '127.0.0.1')
        self.bridge.send = Mock()
        self.ref = reference(groups={})
        self.declarations = {item['identity']: item for item in self.ref['params']}

    def record(self, *args):
        self.bridge.record_param_for([self.seat], 'gain', list(args))
        self.bridge._store_fade_destination([self.seat], 'gain', args[0]) if len(args) == 1 else None

    def tree_value(self):
        driven = oscquery.driven_by_generator(
            self.bridge.automation, [self.seat], self.declarations, time.time())
        return value(build(reference=self.ref, seats=[self.seat], driven=driven), '/0/gain'), driven

    def test_a_scalar_is_published(self):
        self.record(0.7)
        self.assertEqual(self.tree_value()[0], [0.7])

    def test_a_fade_shows_its_destination_from_the_moment_it_starts(self):
        self.bridge.record_param_for([self.seat], 'gain', [0.2, '10s'])
        self.assertEqual(self.bridge.automation['0']['gain']['kind'], 'fade')
        self.assertEqual(self.tree_value(), ([0.2], set()))

    def test_an_lfo_or_loop_publishes_none_while_it_runs(self):
        self.seat['params']['gain'] = 0.4  # what the dashboard stored before the generator
        for args in (['lfo', 'sine', 0, 1, '4s'], ['loop', 1, '1s', 0, '1s']):
            with self.subTest(args=args):
                self.bridge.record_param_for([self.seat], 'gain', args)
                shown, driven = self.tree_value()
                self.assertIsNone(shown)
                self.assertEqual(driven, {(0, 'gain')})
        self.record(0.9)  # a plain value replaces the generator
        self.assertEqual(self.tree_value(), ([0.9], set()))

    def test_the_editor_target_is_keyed_apart_from_seat_zero(self):
        editor = {'id': 0, 'automation_key': 'editor', 'editor': True, 'groups': [], 'params': {}}
        automation = {'editor': {'gain': {'args': ['lfo', 'sine', 0, 1, '4s'], 'kind': 'lfo',
                                          'shape': 'sine', 'free': False, 'sent_at': time.time()}}}
        driven = oscquery.driven_by_generator(automation, [editor, self.seat], self.declarations, time.time())
        self.assertEqual(driven, {('editor', 'gain')})


class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.root, self.host = build(), oscquery.host_info(5552)

    def ask(self, path, query=''):
        return oscquery.answer(self.root, self.host, path, query)

    def test_a_path_returns_its_node_and_subtree(self):
        status, body = self.ask('/')
        self.assertEqual((status, body is self.root), (200, True))
        status, body = self.ask('/strings')
        self.assertEqual((status, body['FULL_PATH']), (200, '/strings'))
        self.assertEqual(self.ask('/all/gain')[1]['TYPE'], 'f')
        self.assertEqual(self.ask('/all/gain/')[0], 200)  # a trailing slash reads the same node
        self.assertEqual(self.ask('/all/voice')[1]['CONTENTS'].keys(), {'cutoff', 'wave'})

    def test_an_address_the_tree_does_not_list_is_404(self):
        for path in ('/nobody', '/all/missing', '/g1', '/9', '/all/p/gain', '/all/e/snap', '/pt', '/all/gain/x'):
            with self.subTest(path=path):
                self.assertEqual(self.ask(path), (404, None))
                self.assertEqual(self.ask(path, 'VALUE'), (404, None))

    def test_host_info_answers_for_any_path(self):
        for path in ('/', '/all', '/nobody'):
            self.assertEqual(self.ask(path, 'HOST_INFO'), (200, self.host))
        self.assertEqual(self.host['OSC_PORT'], 5552)
        self.assertEqual(self.host['NAME'], 'bopOS')
        self.assertEqual(self.host['OSC_TRANSPORT'], 'UDP')
        self.assertNotIn('OSC_IP', self.host)
        self.assertTrue(self.host['EXTENSIONS']['OVERLOADS'])
        self.assertFalse(self.host['EXTENSIONS']['LISTEN'])
        self.assertIs(self.host['EXTENSIONS']['ARGUMENT_NAMES'], True)

    def test_one_attribute_answers_alone(self):
        self.assertEqual(self.ask('/0/gain', 'VALUE'), (200, {'VALUE': [0.5]}))
        self.assertEqual(self.ask('/0/gain', 'TYPE'), (200, {'TYPE': 'f'}))
        self.assertEqual(self.ask('/0/gain', 'RANGE'), (200, {'RANGE': [{'MIN': 0, 'MAX': 1}]}))
        self.assertEqual(self.ask('/0/gain', 'FULL_PATH'), (200, {'FULL_PATH': '/0/gain'}))
        self.assertEqual(self.ask('/', 'DESCRIPTION')[1].keys(), {'DESCRIPTION'})
        self.assertEqual(self.ask('/0/note', 'ARGUMENT_NAMES'),
                         (200, {'ARGUMENT_NAMES': ['pitch', 'velocity']}))

    def test_an_attribute_the_node_does_not_carry_is_204(self):
        self.assertEqual(self.ask('/0/note', 'VALUE'), (204, None))  # an event has no value
        self.assertEqual(self.ask('/all/gain', 'VALUE'), (204, None))  # Seats disagree
        self.assertEqual(self.ask('/0', 'TYPE'), (204, None))  # a container
        self.assertEqual(self.ask('/all/label', 'RANGE'), (204, None))
        self.assertEqual(self.ask('/all/snap', 'ARGUMENT_NAMES'), (204, None))

    def test_an_attribute_the_server_does_not_know_is_400(self):
        for query in ('NOPE', 'UNIT', 'LISTEN', 'value', 'VALUE&RANGE', 'VALUE=1', 'HOST_INFO&VALUE'):
            with self.subTest(query=query):
                self.assertEqual(self.ask('/0/gain', query), (400, None))


class LintTests(unittest.TestCase):
    """The lint has teeth: each rule fails on a tree broken that way."""

    def broken(self, edit):
        tree = copy.deepcopy(build())
        edit(tree['CONTENTS'])
        with self.assertRaises(AssertionError):
            lint.lint(tree)

    def test_each_rule_catches_its_defect(self):
        def drop_description(c): del c['all']['CONTENTS']['gain']['DESCRIPTION']
        def odd_target(c): c['2']['CONTENTS']['gain']['TYPE'] = 'i'
        def reorder(c):
            plane = c['0']['CONTENTS']
            c['0']['CONTENTS'] = dict(reversed(list(plane.items())))
        def bad_path(c): c['all']['CONTENTS']['gain']['FULL_PATH'] = '/all/other'
        def bad_tag(c): c['all']['CONTENTS']['gain']['TYPE'] = 'd'
        def event_value(c): c['all']['CONTENTS']['note']['VALUE'] = [1, 1.0]
        def value_out_of_range(c): c['0']['CONTENTS']['gain']['VALUE'] = [2.0]
        def wrong_ranges(c): c['all']['CONTENTS']['gain']['RANGE'] = [{'MIN': 0}, {'MIN': 0}]
        def overload_value(c): c['all']['CONTENTS']['gain']['OVERLOADS'][0]['VALUE'] = [1, 1]
        def repeated_type(c): c['all']['CONTENTS']['gain']['OVERLOADS'][1]['TYPE'] = 'ff'
        def container_with_type(c): c['all']['TYPE'] = 'f'
        def unnamed(c):
            for target in c.values():
                target.get('CONTENTS', {}).get('gain', {}).pop('ARGUMENT_NAMES', None)
        def names_short(c):
            for target in c.values():
                for form in target.get('CONTENTS', {}).get('gain', {}).get('OVERLOADS', []):
                    form['ARGUMENT_NAMES'] = form['ARGUMENT_NAMES'][:-1]
        def names_repeat(c): c['point']['ARGUMENT_NAMES'][2] = 'x'
        for edit in (unnamed, names_short, names_repeat, drop_description, odd_target, reorder, bad_path, bad_tag, event_value,
                     value_out_of_range, wrong_ranges, overload_value, repeated_type,
                     container_with_type):
            with self.subTest(edit=edit.__name__):
                self.broken(edit)

    def test_duplicate_json_keys_are_refused(self):
        with self.assertRaises(AssertionError):
            lint.loads('{"a": 1, "a": 2}')


if __name__ == '__main__':
    unittest.main()
