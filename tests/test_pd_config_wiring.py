"""Follow the engine's top-level Pd cords, including its private retry bus."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Patch:
    def __init__(self, source):
        self.objects, self.edges = [], []
        depth = 0
        for line in source.splitlines():
            if line.startswith('#N canvas '):
                depth += 1
            elif line.startswith('#X restore '):
                depth -= 1
                if depth == 1:
                    self.objects.append(('restore', ()))
            elif depth == 1 and line.startswith('#X connect '):
                self.edges.append(tuple(map(int, line.rstrip(';').split()[2:])))
            elif depth == 1 and line.startswith('#X '):
                record = re.split(r'(?<!\\),', line.rstrip(';'), maxsplit=1)[0]
                atoms = record.split()
                self.objects.append((atoms[1], tuple(atoms[4:])))
        # A send/receive pair is a cord too; keep abstraction-local names intact.
        for sender, (kind, atoms) in enumerate(self.objects):
            if kind == 'obj' and len(atoms) == 2 and atoms[0] in ('s', 'send'):
                for receiver, (rk, ra) in enumerate(self.objects):
                    if rk == 'obj' and ra in (('r', atoms[1]), ('receive', atoms[1])):
                        self.edges.append((sender, 0, receiver, 0))

    def find(self, kind, *atoms):
        return [i for i, obj in enumerate(self.objects) if obj == (kind, atoms)]

    def reaches(self, start, target, outlet=None):
        pending = [dst for src, out, dst, inlet in self.edges
                   if src == start and (outlet is None or out == outlet) and inlet == 0]
        seen = set()
        while pending:
            node = pending.pop()
            if node == target:
                return True
            if node not in seen:
                seen.add(node)
                pending.extend(dst for src, _, dst, inlet in self.edges
                               if src == node and inlet == 0)
        return False


class ConfigWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patch = Patch((ROOT / 'pd/bopos~.pd').read_text())

    def test_load_connects_before_asking_for_config(self):
        p = self.patch
        asks = p.find('obj', 'oscformat', 'config')
        connects = p.find('msg', 'connect', '127.0.0.1', '7770')
        netsends = p.find('obj', 'netsend', '-u', '-b')
        self.assertTrue(asks and connects and netsends)
        self.assertTrue(any(
            p.reaches(load, trigger) and p.reaches(trigger, connect, outlet=1)
            and p.reaches(trigger, ask, outlet=0)
            and p.reaches(connect, net) and p.reaches(ask, net)
            for load in p.find('obj', 'loadbang')
            for trigger in p.find('obj', 't', 'b', 'b') + p.find('obj', 'trigger', 'b', 'b')
            for connect in connects for ask in asks for net in netsends
        ), 'loadbang must trigger connect on the right, then config on the left')

    def test_identity_stops_the_config_retry_metro(self):
        p = self.patch
        metros = [i for i, (kind, atoms) in enumerate(p.objects)
                  if kind == 'obj' and atoms and atoms[0] == 'metro']
        self.assertTrue(any(
            p.reaches(route, stop, outlet=0) and p.reaches(stop, metro)
            and p.reaches(metro, ask)
            for route in p.find('obj', 'route', 'id', 'groups', 'os', 'audition')
            for stop in p.find('msg', 'stop') + p.find('msg', '0')
            for metro in metros for ask in p.find('obj', 'oscformat', 'config')
        ), 'the id outlet must stop the metro that retries config')


if __name__ == '__main__':
    unittest.main()
