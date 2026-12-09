"""The outside input described as an OSCQuery tree. Pure: no sockets, no state.

`tree()` and `host_info()` build the documents; `answer()` turns one HTTP
request (a path and an optional query) into a status and a body. The listener
that carries them is `oscquery_server.py`. Contract §4.3 holds the rules.

Everything the tree says comes from what is passed in: `osc_input.reference()`
for the patch's controls, and plain Seat, mode and value data for the rest.
"""
import json
import math

import live_params
from python import manifest as schema

SHAPES = ('sine', 'tri', 'saw', 'square', 'sh', 'drift')  # contract §3.3 order
GRAMMAR_NOTE = (
    'Each message replaces whatever was driving this parameter. Also accepted, '
    'typed by hand: durations as strings (250ms, 10s, 1.5m, 2h) in place of '
    'milliseconds; segment lists <a> <dur> <b> <dur> ...; loop before a fade; '
    'a trailing curve c:<n>; LFO options p:<0..1> and f.')
# The attributes a node can carry here, in answer to `?<ATTRIBUTE>`.
ATTRIBUTES = ('FULL_PATH', 'CONTENTS', 'TYPE', 'ACCESS', 'RANGE', 'DESCRIPTION',
              'VALUE', 'OVERLOADS', 'ARGUMENT_NAMES')
EXTENSIONS = {
    'ACCESS': True, 'VALUE': True, 'RANGE': True, 'DESCRIPTION': True,
    'OVERLOADS': True, 'TAGS': False, 'EXTENDED_TYPE': False, 'UNIT': False,
    'CRITICAL': False, 'CLIPMODE': False, 'HTML': False, 'LISTEN': False,
    'PATH_CHANGED': False, 'PATH_RENAMED': False, 'PATH_REMOVED': False,
    'PATH_ADDED': False,
    # Not in the OSCQuery proposal yet: a name per type tag, as qtable v4.3 reads it.
    'ARGUMENT_NAMES': True}


# ---- ranges and wording ------------------------------------------------------

def _whole(value, tag):
    """A bound as its tag wants it: an int tag takes whole numbers only."""
    return int(value) if tag == 'i' and float(value).is_integer() else value


def bounds(decl, event_field=False):
    """One RANGE element for a declared parameter or event field, or None.

    The input rejects an event integer beyond 2^24 (manifest.event_scalar), so
    an event's int field gets that bound where the manifest gives none.
    """
    if decl['kind'] == 'enum':
        return {'VALS': list(range(len(decl['options'])))}
    if decl['kind'] == 'text':
        return None
    low, high = decl.get('min'), decl.get('max')
    if event_field and decl['kind'] == 'int':
        low = -schema.MAX_EVENT_INT if low is None else low
        high = schema.MAX_EVENT_INT if high is None else high
    out = {}
    if low is not None:
        out['MIN'] = _whole(low, decl['tag'])
    if high is not None:
        out['MAX'] = _whole(high, decl['tag'])
    return out or None


def plain(value):
    return str(int(value)) if float(value).is_integer() else str(value)


def span(decl, event_field=False):
    """A declaration's kind and range as words, for a DESCRIPTION."""
    kind = decl['kind']
    if kind == 'enum':
        return 'choice: ' + ', '.join(f'{i} {label}' for i, label in enumerate(decl['options']))
    if kind == 'toggle':
        return 'toggle: 0 off, 1 on'
    if kind == 'text':
        return 'text'
    low, high = decl.get('min'), decl.get('max')
    if event_field and kind == 'int':  # the bounds the input enforces, as bounds() gives them
        low = -schema.MAX_EVENT_INT if low is None else low
        high = schema.MAX_EVENT_INT if high is None else high
    if low is not None and high is not None:
        return f'{kind} {plain(low)} to {plain(high)}'
    if low is not None:
        return f'{kind}, {plain(low)} or more'
    if high is not None:
        return f'{kind}, {plain(high)} or less'
    return kind


def _ranged(node, elements):
    if any(element is not None for element in elements):
        node['RANGE'] = elements
    return node


def _count(number, word):
    return f'{number} {word}' + ('' if number == 1 else 's')


# ---- nodes -------------------------------------------------------------------

def gestures(decl):
    """The fixed-signature §3.3 forms of a float or int parameter, as OVERLOADS."""
    tag, value, ms = decl['tag'], bounds(decl), {'MIN': 0}
    forms = (
        (tag + 'f', 'Fade to a value over a duration in milliseconds, from the current value',
         [value, ms], ['to', 'duration_ms']),
        (tag + tag + 'f', 'Fade from the first value to the second over a duration in milliseconds',
         [value, value, ms], ['from', 'to', 'duration_ms']),
        ('s', 'Stop: freeze at the current output', [{'VALS': ['stop']}], ['command']),
        # The period must be above 0 and MIN can't say "above". 1 ms names no
        # value the nodes reject, and leaves out sub-millisecond periods they accept.
        ('ss' + tag + tag + 'f', 'LFO: shape, minimum, maximum, period in milliseconds (above 0)',
         [{'VALS': ['lfo']}, {'VALS': list(SHAPES)}, value, value, {'MIN': 1}],
         ['command', 'shape', 'min', 'max', 'period_ms']),
    )
    return [_ranged({'TYPE': types, 'ACCESS': 2, 'ARGUMENT_NAMES': names, 'DESCRIPTION': text},
                    elements)
            for types, text, elements, names in forms]


def param_node(path, decl, where, value):
    node = {'FULL_PATH': path, 'TYPE': decl['tag'], 'ACCESS': 3, 'ARGUMENT_NAMES': ['value']}
    if value is not None:
        node['VALUE'] = [value]
    _ranged(node, [bounds(decl)])
    text = f"{decl.get('description') or decl['identity']}, on {where} ({span(decl)})."
    if decl['kind'] in ('float', 'int'):
        node['DESCRIPTION'] = f'{text} One value sets it. {GRAMMAR_NOTE}'
        node['OVERLOADS'] = gestures(decl)
    else:
        node['DESCRIPTION'] = text
    return node


def event_node(path, decl, where, several):
    fields = decl['fields']
    node = {'FULL_PATH': path, 'TYPE': ''.join(f['tag'] for f in fields), 'ACCESS': 2}
    if fields:  # an event with no fields has an empty TYPE and nothing to name
        node['ARGUMENT_NAMES'] = [f['name'] for f in fields]
    _ranged(node, [bounds(f, event_field=True) for f in fields])
    text = f"{decl.get('description') or decl['identity']}, on {where}."
    if fields:
        listed = '; '.join(
            f"{f['name']} ({span(f, event_field=True)}" + (f", optional, default {f['default']!r})"
                                                            if f['optional'] else ')')
            + (': ' + f['description'].removesuffix('.') if f.get('description') else '')
            for f in fields)
        text += f' Fields: {listed}. Numbers outside a declared range are clamped.'
        if any(f['kind'] == 'text' for f in fields):
            text += ' Text is 1 to 255 printable ASCII characters with no spaces, or the message is rejected.'
        if any(f['optional'] for f in fields):
            text += ' Trailing optional fields may be left off.'
    else:
        text += ' No arguments.'
    node['DESCRIPTION'] = text + (
        ' The dashboard adds the time: the Seats fire it together, after the event lead (/bop/lead).'
        if several else ' The dashboard adds the time: it fires after the event lead (/bop/lead).')
    return node


def _place(contents, base, identity, leaf, plane_word):
    """Hang a method at base/identity, making a container per path segment."""
    segments = identity.split('/')
    for depth, segment in enumerate(segments[:-1], 1):
        path = base + '/' + '/'.join(segments[:depth])
        inner = contents.setdefault(segment, {
            'FULL_PATH': path, 'DESCRIPTION': f"{plane_word} under {'/'.join(segments[:depth])}"})
        contents = inner.setdefault('CONTENTS', {})
    # A control that is also another identity's parent keeps both faces,
    # whichever of the two the manifest lists first.
    existing = contents.get(segments[-1], {})
    contents[segments[-1]] = {**leaf, **({'CONTENTS': existing['CONTENTS']}
                                         if 'CONTENTS' in existing else {})}


def _ordered(contents):
    """Contract §8's tree order: the entries at a path, then its sub-nodes."""
    for child in contents.values():
        if 'CONTENTS' in child:
            child['CONTENTS'] = _ordered(child['CONTENTS'])
    return {**{k: v for k, v in contents.items() if 'TYPE' in v},
            **{k: v for k, v in contents.items() if 'TYPE' not in v}}


# ---- VALUE -------------------------------------------------------------------

def driven_by_generator(automation, seats, params, now):
    """The (target key, identity) pairs an LFO or a loop is driving right now.

    The dashboard stores nothing while a periodic generator runs, so the value
    it last held would be stale: those pairs publish no VALUE. A fade is not
    among them, since its destination is stored as soon as it starts.
    """
    out = set()
    for seat in seats:
        key = live_params.automation_key(seat)
        for identity, entry in (automation.get(key) or {}).items():
            decl = params.get(identity)
            if decl is None:
                continue
            spec = live_params.automation_spec(entry, decl)
            if spec is not None and spec.kind in ('lfo', 'loop') \
                    and live_params.automation_active(entry, decl, now):
                out.add((seat['id'] if key == str(seat.get('id')) else key, identity))
    return out


def _held(decl, params, key, driven):
    """What one target holds for a parameter, or None when no value is known.

    The stored value, or the declared default when none is stored (the way the
    dashboard builds a device's values). An explicit null is the dashboard's
    "unknown" marker; a value outside the published range is left out rather
    than published against its own RANGE.
    """
    identity = decl['identity']
    if (key, identity) in driven:
        return None
    raw = params[identity] if identity in params else decl.get('default')
    value = live_params.canonicalize_value(decl, raw) if raw is not None else None
    if value is None:
        return None
    if decl['kind'] == 'enum':
        return value if 0 <= value < len(decl['options']) else None
    if decl['kind'] != 'text':
        if decl.get('min') is not None and value < decl['min']:
            return None
        if decl.get('max') is not None and value > decl['max']:
            return None
    return value


def _shared(decl, members, driven):
    """The one value every member holds, or None when they differ or none are known."""
    held = {json.dumps(_held(decl, params, key, driven)) for params, key in members}
    value = json.loads(held.pop()) if len(held) == 1 else None
    return value


# ---- the tree ----------------------------------------------------------------

def _target(name, text, where, value_of, ref, several=True):
    """One target's subtree. `value_of(decl)` is the VALUE a parameter shows, or None."""
    node = {'FULL_PATH': '/' + name, 'DESCRIPTION': text, 'CONTENTS': {}}
    by_plane = {'p': {item['identity']: item for item in ref['params']},
                'e': {item['identity']: item for item in ref['events']}}
    base = f'/{name}'
    for plane, identity in ref['order']:
        decl = by_plane[plane][identity]
        leaf = (param_node(f'{base}/{identity}', decl, where, value_of(decl))
                if plane == 'p' else event_node(f'{base}/{identity}', decl, where, several))
        _place(node['CONTENTS'], base, identity, leaf, 'Controls')
    node['CONTENTS'] = _ordered(node['CONTENTS'])
    return node


def _fixed(master, muted, lead_ms):
    """/bop/* and /point: the same whatever the patch."""
    unit = {'MIN': 0, 'MAX': 1}
    bop = {'FULL_PATH': '/bop', 'DESCRIPTION': 'Dashboard commands', 'CONTENTS': {
        'master': {
            'FULL_PATH': '/bop/master', 'TYPE': 'f', 'ACCESS': 3, 'ARGUMENT_NAMES': ['level'],
            'VALUE': [canonical(master)], 'RANGE': [unit],
            'DESCRIPTION': 'Master level of the whole installation. One value sets it. '
                           'The duration also accepts a string: 250ms, 10s, 1.5m, 2h.',
            'OVERLOADS': [{'TYPE': 'ff', 'ACCESS': 2, 'RANGE': [unit, {'MIN': 0}],
                           'ARGUMENT_NAMES': ['level', 'duration_ms'],
                           'DESCRIPTION': 'Fade the master to a level over a duration in milliseconds'}]},
        'mute': {
            'FULL_PATH': '/bop/mute', 'TYPE': 'i', 'ACCESS': 3, 'ARGUMENT_NAMES': ['muted'],
            'VALUE': [int(bool(muted))], 'RANGE': [unit],
            'DESCRIPTION': 'MUTE ALL: 1 mutes every Seat, 0 unmutes'},
        'lead': {
            'FULL_PATH': '/bop/lead', 'TYPE': 'i', 'ACCESS': 3, 'ARGUMENT_NAMES': ['lead_ms'],
            'VALUE': [int(lead_ms)], 'RANGE': [{'MIN': 0, 'MAX': 10000}],
            'DESCRIPTION': 'Event lead time in whole milliseconds: how far ahead the dashboard '
                           'stamps each event so every Seat fires it together'},
    }}
    point = {
        'FULL_PATH': '/point', 'TYPE': 'ifffi', 'ACCESS': 2,
        'ARGUMENT_NAMES': ['id', 'x', 'y', 'radius', 'falloff'],
        'RANGE': [{'MIN': 0}, None, None, None, {'VALS': [0, 1, 2]}],
        'DESCRIPTION': 'Set one point: id, x, y, radius, falloff (0 linear, 1 smooth, 2 gauss). The '
                       'other points hold. Sending makes you the points driver: the dashboard stops '
                       'sending its own points until the operator takes them back. Also accepted, '
                       'typed by hand: a whole frame <n> then <id> <x> <y> <r> <f> for each point, '
                       'which replaces the set; and the short address /pt.',
        'CONTENTS': {'clear': {
            'FULL_PATH': '/point/clear', 'TYPE': 'i', 'ACCESS': 2, 'RANGE': [{'MIN': 0}],
            'ARGUMENT_NAMES': ['id'],
            'DESCRIPTION': 'Remove one point by id. Also makes you the points driver. '
                           'Short address: /pt/clear.'}}}
    return {'bop': bop, 'point': point}


def canonical(value):
    """A master level as the wire carries it (six significant figures)."""
    return live_params.canonical_float(value) if isinstance(value, (int, float)) \
        and not isinstance(value, bool) and math.isfinite(value) else 1.0


def tree(reference, seats, mode, patch, master=1.0, muted=False, lead_ms=500,
         editor=None, driven=frozenset()):
    """The whole tree, built from current state.

    reference  osc_input.reference(manifest, groups), for the active manifest
    seats      [{'id', 'name', 'groups': [ids], 'params': {identity: value}}]
    mode       'Live', 'Simulation' or 'Patch Edit'
    patch      the patch name the controls come from, or None
    editor     in Patch Edit, the editor's {identity: value}; only `all` and `0`
               reach its audition engine, so only they carry values
    driven     (key, identity) pairs a generator is driving (no VALUE for them);
               a Seat's key is its id, the editor's is 'editor'
    """
    seats = sorted(seats, key=lambda seat: seat['id'])
    contents = _fixed(master, muted, lead_ms)
    editing = mode == 'Patch Edit'
    edit_members = [(editor or {}, 'editor')]

    def values_for(members):
        return lambda decl: _shared(decl, members, driven) if members else None

    def seat_members(rows):
        return [(row.get('params') or {}, row['id']) for row in rows]

    def target(name, text, where, rows, several=True):
        members = seat_members(rows)
        if editing:
            members = edit_members if name in ('all', '0') else []
        return _target(name, text, where, values_for(members), reference, several)

    contents['all'] = target('all', f'Every Seat ({len(seats)})', 'every Seat', seats)
    for group in reference['groups']:
        name = group['name']  # state.py repairs an empty name on load, so there always is one
        rows = [seat for seat in seats if group['id'] in seat.get('groups', ())]
        listed = ', '.join(str(seat['id']) for seat in rows) or 'none'
        contents[name] = target(
            name, f"Group {name} (also g{group['id']}). Seats: {listed}", f'group {name}', rows)
    for seat in seats:
        label = f"Seat {seat['id']}" + (f" ({seat['name']})" if seat.get('name') else '')
        contents[str(seat['id'])] = target(str(seat['id']), label, label, [seat], several=False)
    now = (f"Now: {mode}, patch {patch}" if patch else f'Now: {mode}, no patch')
    return {
        'FULL_PATH': '/',
        'DESCRIPTION': (
            f"bopOS dashboard, outside input. {now}, {_count(len(seats), 'Seat')}, "
            f"{_count(len(reference['groups']), 'group')}. Send OSC over UDP to the port "
            'HOST_INFO names; nothing is sent back. Addresses are /<target>/<identity> for '
            'parameters and events. Listed targets: all, each group by name, each Seat by number. '
            'Every listed target has the same parameters and events. '
            'Also accepted, not listed: g<id> for a group, a Seat number that has no Seat yet, '
            'the explicit /p/ and /e/ forms, and /pt for '
            '/point.' + (' In Patch Edit only all and 0 reach the audition engine.'
                         if editing else '')),
        'CONTENTS': contents}


def host_info(input_port):
    """HOST_INFO. OSC_IP is left out: the OSC server shares the OSCQuery server's address."""
    return {'NAME': 'bopOS', 'OSC_PORT': input_port, 'OSC_TRANSPORT': 'UDP',
            'EXTENSIONS': dict(EXTENSIONS)}


# ---- requests ----------------------------------------------------------------

def find(root, path):
    """The node at an OSC address, or None. `/` is the root."""
    node = root
    for segment in [part for part in path.split('/') if part]:
        node = (node.get('CONTENTS') or {}).get(segment)
        if node is None:
            return None
    return node


def answer(root, host, path, query):
    """(status, document) for a GET of `path` with the raw `query` string.

    404: no such address. 204: the attribute is one this server has but this
    node doesn't carry. 400: a name the server doesn't recognise or support, or
    more than one. HOST_INFO answers whatever the path.
    """
    if query == 'HOST_INFO':
        return 200, host
    node = find(root, path)
    if node is None:
        return 404, None
    if not query:
        return 200, node
    if query not in ATTRIBUTES:
        return 400, None
    if query not in node:
        return 204, None
    return 200, {query: node[query]}
