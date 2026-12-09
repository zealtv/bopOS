"""S4, the point driver rule: one sender at a time, server-side.

The driver is whoever last sent a point message (Seats, Show or Input). While
it is not Seats the dashboard sends no authored motion, edit or clear, catch-up
carries the set the fleet was last sent, and Take over sends one full authored
frame.
"""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dashboard'))
from observed_points import ObservedPoints
from osc_bridge import OSCBridge
from show_engine import ShowEngine
from ws_handlers import WSHandlers

AUTHORED = {0: {'id': 0, 'x': 1., 'y': 2., 'r': 3., 'falloff': 1},
            1: {'id': 1, 'x': 4., 'y': 5., 'r': 2., 'falloff': 0}}


class Clock:
    now = 100.

    def __call__(self):
        return self.now


def make_bridge(clock):
    state = SimpleNamespace(data={'points': {k: dict(v) for k, v in AUTHORED.items()}},
                            devices={})
    bridge = OSCBridge(state, Mock(), 0, 0, '127.0.0.1', stream_port=0)
    bridge.observed_points = ObservedPoints(clock=clock)
    bridge._send_to = Mock(return_value=True)
    return bridge


def wire(bridge):
    return [(c.args[0], list(c.args[1])) for c in bridge._send_to.call_args_list]


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.bridge = make_bridge(self.clock)
        self.model = self.bridge.observed_points

    def outside(self, args=(1, 7, 9., 8., 1., 2)):
        self.bridge.send('/pt', list(args), source='input', sender='192.0.2.9')
        self.bridge._send_to.reset_mock()

    def test_seats_drives_until_something_else_sends(self):
        self.assertTrue(self.model.seats_drives())
        self.assertIsNone(self.bridge.observed_points.snapshot()['driver'])
        self.assertTrue(self.bridge.upsert_point(dict(AUTHORED[0])))
        self.assertEqual(self.model.snapshot()['driver']['source'], 'seats')

    def test_outside_sender_takes_the_driver_and_since_marks_its_run(self):
        with patch('osc_bridge.time.time', return_value=50.):
            self.bridge.send('/pt', [1, 7, 9., 8., 1., 2], source='input', sender='a')
        with patch('osc_bridge.time.time', return_value=51.):
            self.bridge.send('/pt', [1, 7, 9., 8., 1., 2], source='input', sender='a')
        snap = self.model.snapshot()
        self.assertEqual((snap['driver']['source'], snap['driver']['sender']), ('input', 'a'))
        self.assertEqual((snap['since'], snap['driver']['sent_at']), (50., 51.))
        with patch('osc_bridge.time.time', return_value=60.):
            self.bridge.send('/pt', [1, 7, 9., 8., 1., 2], source='input', sender='b')
        self.assertEqual(self.model.snapshot()['since'], 60.)

    def test_editor_scratch_never_takes_the_driver(self):
        self.bridge.send_editor_point(dict(AUTHORED[0]))
        self.assertTrue(self.model.seats_drives())
        self.assertIsNone(self.model.snapshot()['driver'])

    def test_quiet_after_two_seconds_of_silence(self):
        self.outside()
        self.assertTrue(self.model.snapshot()['live'])
        self.clock.now += 1.9
        self.assertTrue(self.model.live())
        self.clock.now += 0.2
        snap = self.model.snapshot()
        self.assertFalse(snap['live'])
        self.assertTrue(snap['can_take_over'])

    def test_a_connect_burst_snapshot_cannot_swallow_the_quiet_update(self):
        self.outside()
        self.model.take_update()
        self.clock.now += 3.
        self.model.snapshot()                       # a browser connecting just now
        update = self.model.take_update()
        self.assertIsNotNone(update)                # the browsers already open still hear it
        self.assertFalse(update['live'])
        self.assertIsNone(self.model.take_update())

    def test_going_quiet_is_pushed_without_another_message(self):
        self.outside()
        self.model.take_update()
        self.assertIsNone(self.model.take_update())
        self.clock.now += 2.1
        update = self.model.take_update()
        self.assertFalse(update['live'])
        self.assertIsNone(self.model.take_update())

    def test_edits_motion_and_clears_are_refused_while_outside_drives(self):
        self.outside()
        self.assertFalse(self.bridge.upsert_point({'id': 5, 'x': 1., 'y': 1., 'r': 1., 'falloff': 1}))
        self.assertFalse(self.bridge.clear_point(0))
        self.bridge.send_points_frame()
        self.assertEqual(wire(self.bridge), [])
        self.assertEqual(set(self.bridge.state.data['points']), {0, 1})
        self.assertNotIn(5, self.bridge.state.data['points'])

    def test_refusal_holds_after_the_old_two_second_hand_back(self):
        self.outside()
        self.clock.now += 60.
        self.assertFalse(self.bridge.upsert_point(dict(AUTHORED[0])))
        self.bridge.send_points_frame()
        self.assertEqual(wire(self.bridge), [])

    def test_points_loop_sends_no_authored_motion_while_outside_drives(self):
        self.bridge.state.data['points'][0]['motion'] = {
            'type': 'bounce', 'origin': [1., 2.], 'velocity': [.7, .4], 'bounds': [10., 8.]}
        self.outside()

        async def run():
            self.bridge.broadcast = Mock()
            task = asyncio.ensure_future(self.bridge.points_loop())
            await asyncio.sleep(0.15)
            task.cancel()
            await task
        asyncio.run(run())
        self.assertEqual(wire(self.bridge), [])
        self.bridge.broadcast.assert_not_called()

    def test_catchup_carries_the_observed_set_not_the_authored_one(self):
        self.outside()
        before = self.model.snapshot()
        self.bridge.send_points_catchup()
        self.assertEqual(wire(self.bridge), [('/pt', [1, 7, 9., 8., 1., 2])])
        after = self.model.snapshot()
        self.assertEqual(after['driver'], before['driver'])      # catch-up isn't a new send
        self.assertEqual(after['last_message'], before['last_message'])
        self.assertEqual(after['live'], before['live'])

    def test_catchup_carries_the_authored_set_while_seats_drives(self):
        self.bridge.send_points_catchup()
        self.assertEqual(wire(self.bridge)[0][1][0], 2)
        self.assertEqual(wire(self.bridge)[0][1][1], 0)

    def test_take_over_sends_one_full_authored_frame_and_seats_drives(self):
        self.outside()
        self.clock.now += 2.5
        self.assertTrue(self.bridge.take_over_points())
        sent = wire(self.bridge)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], '/pt')
        self.assertEqual(sent[0][1], [2, 0, 1., 2., 3., 1, 1, 4., 5., 2., 0])
        self.assertTrue(self.model.seats_drives())
        self.assertEqual(set(self.model.snapshot()['points']), {'0', '1'})
        self.assertTrue(self.bridge.upsert_point(dict(AUTHORED[0])))  # editing resumes

    def test_take_over_waits_for_an_outside_sender_to_go_quiet(self):
        self.outside()
        self.clock.now += 1.0
        self.assertFalse(self.model.can_take_over())
        self.assertFalse(self.bridge.take_over_points())
        self.assertEqual(wire(self.bridge), [])
        self.assertFalse(self.model.seats_drives())

    def test_take_over_with_no_authored_points_sends_an_empty_frame(self):
        self.bridge.state.data['points'] = {}
        self.outside()
        self.clock.now += 3.
        self.assertTrue(self.bridge.take_over_points())
        self.assertEqual(wire(self.bridge), [('/pt', [0])])
        self.assertEqual(self.model.snapshot()['points'], {})

    def test_changing_the_execution_target_forgets_points_driver_and_since(self):
        self.outside()
        self.assertIn('7', self.model.snapshot()['points'])
        self.bridge.set_target('127.0.0.2')
        fresh = self.bridge.observed_points
        snap = fresh.snapshot()
        self.assertEqual((snap['points'], snap['driver'], snap['since']), ({}, None, None))
        self.assertTrue(fresh.seats_drives())
        self.assertIs(fresh.clock, self.clock)
        self.assertIsNotNone(fresh.take_update() or None)    # browsers hear it next tick

    def test_changing_target_sends_no_catchup_of_the_old_set(self):
        self.outside()
        self.bridge.set_target('127.0.0.2')
        self.bridge.send_points_catchup()
        (address, args), = wire(self.bridge)
        self.assertEqual((address, args[0], args[1::5]), ('/pt', 2, [0, 1]))   # authored ids, not 7

    def test_show_step_is_the_driver_and_take_over_is_immediate(self):
        engine = ShowEngine(self.bridge, AsyncMock())
        engine._send_message({'address': '/pt', 'target': ['all'],
                              'args': [{'value': v} for v in [0, 6., 6., 2., 1]]})
        snap = self.model.snapshot()
        self.assertEqual(snap['driver']['source'], 'show')
        self.assertTrue(snap['live'])
        self.assertTrue(snap['can_take_over'])           # no 2 s wait after a Show step
        self.assertFalse(self.bridge.upsert_point(dict(AUTHORED[0])))
        self.bridge._send_to.reset_mock()
        self.assertTrue(self.bridge.take_over_points())
        self.assertTrue(self.model.seats_drives())

    def test_take_over_is_a_no_op_while_seats_drives(self):
        self.assertFalse(self.bridge.take_over_points())
        self.assertEqual(wire(self.bridge), [])


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_monitor_send_drives_like_a_show_step_and_take_over_is_immediate(self):
        bridge = make_bridge(Clock())
        handlers = WSHandlers.__new__(WSHandlers)
        handlers.osc, handlers.state = bridge, bridge.state
        handlers.broadcast = AsyncMock()
        handlers.clean_monitor_message = lambda data: (data['address'], data['args'], None)
        await handlers._ws_monitor_send(
            'monitor_send', {'address': '/pt', 'args': [5, 1., 1., 1., 1]}, None)
        snap = bridge.observed_points.snapshot()
        self.assertEqual(snap['driver']['source'], 'monitor')
        self.assertFalse(bridge.observed_points.seats_drives())
        self.assertTrue(snap['can_take_over'])           # no 2 s wait, no full frame sent
        self.assertEqual(len(wire(bridge)), 1)
        self.assertTrue(bridge.take_over_points())
        self.assertTrue(bridge.observed_points.seats_drives())

    async def test_second_browser_cannot_edit_or_clear_while_outside_drives(self):
        clock = Clock()
        bridge = make_bridge(clock)
        bridge.send('/pt', [1, 7, 9., 8., 1., 2], source='input', sender='x')
        bridge._send_to.reset_mock()
        handlers = WSHandlers.__new__(WSHandlers)
        handlers.osc, handlers.state = bridge, bridge.state
        handlers.broadcast = AsyncMock()
        await handlers._ws_set_point('set_point', {'point': {'id': 3, 'x': 1, 'y': 1}}, None)
        await handlers._ws_clear_point('clear_point', {'id': 0}, None)
        self.assertEqual(wire(bridge), [])
        self.assertEqual(set(bridge.state.data['points']), {0, 1})
        await handlers._ws_take_over_points('take_over_points', {}, None)
        self.assertEqual(wire(bridge), [])               # outside still sending
        clock.now += 2.5
        await handlers._ws_take_over_points('take_over_points', {}, None)
        self.assertEqual(len(wire(bridge)), 1)
        await handlers._ws_set_point('set_point', {'point': {'id': 3, 'x': 1, 'y': 1}}, None)
        self.assertIn(3, bridge.state.data['points'])


if __name__ == '__main__':
    unittest.main()
