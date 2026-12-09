"""Generic dense manifest shared by editor presentation and round-trip checks."""
import json
from pathlib import Path
from project_fixture import project_path, data_root


def write_fixture(root):
    root = Path(root)
    patch = root / 'patches' / 'table-demo'
    patch.mkdir(parents=True)
    (patch / 'main.bin').write_bytes(b'editor-fixture')
    fields = [
        {'name': 'file', 'kind': 'text'},
        {'name': 'gain', 'kind': 'float', 'min': 0, 'max': 1, 'default': .5, 'optional': True},
        {'name': 'mode', 'kind': 'enum', 'options': ['soft', 'bright'], 'default': 0, 'optional': True},
        {'name': 'count', 'kind': 'int', 'min': 0, 'max': 8, 'default': 2, 'optional': True},
        {'name': 'loop', 'kind': 'toggle', 'default': 0, 'optional': True},
    ]
    events = [{'path': path.split('/'), 'name': name, 'fields': fields if i == 0 else
               ([{'name': 'file', 'kind': 'text'}] if i == 4 else []), 'dashboard': i % 2 == 0}
              for i, (path, name) in enumerate([
                  ('voice', 'play'), ('voice', 'stop'), ('motion', 'start'), ('motion', 'stop'),
                  ('texture', 'play'), ('texture', 'stop'), ('point/0', 'start'), ('point/0', 'stop')])]
    params = []
    for i, (path, name, kind) in enumerate([
            ('voice', 'gain', 'float'), ('voice', 'loop', 'toggle'), ('voice', 'folder', 'text'),
            ('texture', 'gain', 'float'), ('motion/axis', 'slope', 'float'),
            ('motion/axis', 'angle', 'int'), ('voice', 'mode', 'enum'),
            ('point/0', 'gain', 'float'), ('point/1', 'gain', 'float')]):
        p = {'path': path.split('/'), 'name': name, 'kind': kind, 'dashboard': i % 2 == 0}
        if kind in ('float', 'int'): p.update(min=0, max=1 if kind == 'float' else 360, default=0)
        elif kind == 'text': p['default'] = 'samples'
        elif kind == 'enum': p.update(options=['soft', 'bright'], default=1)
        else: p['default'] = 0
        params.append(p)
    manifest = patch / 'bopos.patch.json'
    manifest.write_text(json.dumps({'engine': 'test', 'entrypoint': 'main.bin', 'params': params,
        'events': events, 'caps': [], 'slots': [], 'io_modules': [
            {'name': 'motion', 'type': 'lis3dh', 'address': '0x19', 'optional': True}]}, indent=2) + '\n')
    project = project_path(root / 'data')
    project.write_text(json.dumps({'schema': 1, 'patches': ['table-demo'],
        'fleet_patch': {'name': 'table-demo'}, 'seats': {}}))
    data = data_root(project)
    assets = root / 'assets'
    assets.mkdir()
    return data, str(root / 'patches'), str(assets), manifest
