"""Lint for an OSCQuery tree of the outside input: what a client can read it for.

Shared by `test_oscquery.py` (trees built in-process) and `verify_oscquery.py`
(a tree fetched from a running dashboard). The rules are the ones an importing
client leans on, plus two promises of contract §4.3: every listed target has
the same subtree, order included, and inside a target a container lists its
entries before its sub-nodes.
"""
import json
import re

# Targets are everything under the root except the fixed command nodes.
FIXED = ('bop', 'point')


def unique(pairs):
    """object_pairs_hook: a JSON object may not repeat a key."""
    out = {}
    for key, value in pairs:
        assert key not in out, f'duplicate JSON key {key}'
        out[key] = value
    return out


def loads(text):
    return json.loads(text, object_pairs_hook=unique)


def walk(node, name=None, parent=None):
    yield node, name, parent
    for child_name, child in node.get('CONTENTS', {}).items():
        yield from walk(child, child_name, node)


def shape(node, prefix):
    """A target subtree with its own name, values and wording taken out."""
    out = {key: value for key, value in node.items()
           if key not in ('VALUE', 'DESCRIPTION', 'CONTENTS', 'FULL_PATH')}
    assert node['FULL_PATH'].startswith(prefix)
    out['FULL_PATH'] = node['FULL_PATH'][len(prefix):]
    if 'OVERLOADS' in node:
        out['OVERLOADS'] = [{k: v for k, v in form.items() if k != 'DESCRIPTION'}
                            for form in node['OVERLOADS']]
    if 'CONTENTS' in node:
        out['CONTENTS'] = [[name, shape(child, prefix)] for name, child in node['CONTENTS'].items()]
    return out


def lint(tree):
    """Assert every rule on every node; return counts of what was seen."""
    counts = {'containers': 0, 'methods': 0, 'overloads': 0}
    targets = [name for name in tree['CONTENTS'] if name not in FIXED]
    shapes = {json.dumps(shape(tree['CONTENTS'][name], '/' + name)) for name in targets}
    assert len(shapes) == 1, 'every target subtree has the same shape, order included'
    counts['targets'] = len(targets)
    for target in targets:
        assert not {'p', 'e'} & tree['CONTENTS'][target]['CONTENTS'].keys(), 'no plane containers'
    for node, name, parent in walk(tree):
        path = node['FULL_PATH']
        kinds = ['TYPE' in child for child in node.get('CONTENTS', {}).values()]
        if path.split('/')[1:2] and path.split('/')[1] in targets:
            assert kinds == sorted(kinds, reverse=True), f'{path}: entries come before sub-nodes'
        if parent is not None:  # FULL_PATH agrees with the CONTENTS names
            assert path == parent['FULL_PATH'].rstrip('/') + '/' + name, path
        assert node.get('DESCRIPTION'), f'{path}: every method and container has a DESCRIPTION'
        if 'TYPE' not in node:
            counts['containers'] += 1
            assert 'CONTENTS' in node and 'ACCESS' not in node, path
            continue
        counts['methods'] += 1
        forms = [node, *node.get('OVERLOADS', [])]
        counts['overloads'] += len(forms) - 1
        assert len({form['TYPE'] for form in forms}) == len(forms), f'{path}: distinct TYPEs'
        for form in forms:
            tags, primary = form['TYPE'], form is node
            assert re.fullmatch(r'[fis]{0,16}', tags), f'{path}: only f, i, s; at most 16'
            assert form['ACCESS'] in (2, 3), path
            if not primary:
                assert form['ACCESS'] == 2 and 'VALUE' not in form, f'{path}: command overload'
                assert form.get('DESCRIPTION') and 'RANGE' in form, f'{path}: overload says what it is'
                assert 'CONTENTS' not in form and 'FULL_PATH' not in form, path
            if form['ACCESS'] == 2:
                assert 'VALUE' not in form, f'{path}: an event carries no VALUE'
            names = form.get('ARGUMENT_NAMES', [])
            assert isinstance(names, list) and len(names) == len(tags), f'{path}: a name per argument'
            assert all(type(n) is str and n for n in names), f'{path}: names are non-empty strings'
            assert len(set(names)) == len(names), f'{path}: names differ within one TYPE'
            ranges = form.get('RANGE', [None] * len(tags))
            assert isinstance(ranges, list) and len(ranges) == len(tags), f'{path}: RANGE per argument'
            for tag, item in zip(tags, ranges):
                item = item or {}
                assert set(item) <= {'MIN', 'MAX', 'VALS'}, path
                if 'VALS' in item:
                    assert 1 <= len(item['VALS']) <= 64 and len(item) == 1, path
                    assert all(type(v) is {'s': str, 'i': int, 'f': float}[tag] for v in item['VALS']), path
                for end in ('MIN', 'MAX'):
                    if end in item:
                        assert tag in 'fi' and (tag == 'f' or type(item[end]) is int), path
                if 'MIN' in item and 'MAX' in item:
                    assert item['MIN'] < item['MAX'], path
            if 'VALUE' in form:
                assert len(form['VALUE']) == len(tags), path
                for tag, value, item in zip(tags, form['VALUE'], ranges):
                    item = item or {}
                    assert type(value) is {'s': str, 'i': int, 'f': float}[tag] or (
                        tag == 'f' and type(value) is int), f'{path}: VALUE matches TYPE'
                    if tag != 's':
                        assert item.get('MIN', value) <= value <= item.get('MAX', value), path
                    assert value in item.get('VALS', [value]), path
    return counts
