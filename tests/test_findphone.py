"""The lost phone: collect/findphone.py with a command of the test's own, and find_phone as an action of Wise One's.
No phone rings."""
import os
import stat
import tempfile
import unittest

from piwnica_dashboard import actions, config, phone, talk, wise_one as wo
from piwnica_dashboard.collect import findphone

NOON = 1_790_000_000.0


class Tmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name

    def script(self, body):
        path = os.path.join(self.dir, 'ring')
        with open(path, 'w') as f:
            f.write(f'#!/bin/sh\necho "$#:$*" >> {self.dir}/calls\n{body}\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return {'find_phone_command': [path]}

    def calls(self):
        with open(os.path.join(self.dir, 'calls')) as f:
            return f.read().splitlines()


class TestCommand(Tmp):
    def test_it_rings_and_stops_and_says_the_last_line(self):
        sec = self.script('echo szukam; echo "Dzwoni."; echo')
        self.assertEqual(findphone.ring(sec), {'ok': True, 'message': 'Dzwoni.'})
        self.assertEqual(findphone.ring(sec, stop=True)['ok'], True)
        self.assertEqual(self.calls(), ['0:', '1:--stop'])

    def test_trouble_is_told(self):
        self.assertEqual(findphone.ring(self.script('echo "Telefon milczy."; exit 1')), {'error': 'Telefon milczy.'})
        self.assertEqual(findphone.ring(self.script('exit 3')), {'error': 'kod 3'})
        self.assertIn('FileNotFoundError', findphone.ring({'find_phone_command': [self.dir + '/none']})['error'])

    def test_no_command_no_ringing(self):
        for odd in (None, [], '', 'rm -rf x', [7], ['']):
            self.assertEqual(findphone.command({'find_phone_command': odd}), [])
        self.assertIn('error', findphone.ring({}))
        self.assertEqual(config.DEFAULTS['wise_one']['find_phone_command'], [])


class TestAction(Tmp):
    def make(self, result=None, **sec):
        self.jobs, self.rang = [], []
        self.result = result or {'ok': True, 'message': 'Telefon dzwoni.'}
        w = wo.WiseOne(dict({'find_phone_command': ['x'], 'auto_actions': ['find_phone']}, **sec),
                       path=os.path.join(self.dir, 'wise-one.json'), clock=lambda: NOON, log=lambda s: None,
                       spawn=self.jobs.append, front=lambda: None,
                       talker=lambda text, now: {'text': 'Już go wołam.', 'mood': 'happy', 'error': None,
                                                 'action': {'kind': 'find_phone', 'text': 'rm -rf', 'more': '--zle'}},
                       phone_ringer=lambda stop=False: (self.rang.append(stop), self.result)[1])
        return w

    def ask(self, w):
        w.said('gdzie mój telefon?')
        self.jobs.pop(0)()
        return w.step()

    def trail(self, w):
        return [d['what'] for d in w.journal.tail()]

    def test_it_rings_at_once_outside_the_lock_and_can_be_silenced(self):
        w = self.make()
        q = self.ask(w)
        self.assertEqual((self.rang, q['text']), ([], 'Już go wołam.'))  # a job of its own: the bubble is not held up
        self.assertIn('Dzwonię…', q['note'])
        self.jobs.pop(0)()
        q = w.step()
        self.assertEqual((self.rang, q['note'], q['text']), ([False], 'Telefon dzwoni.', 'Już go wołam.'))
        self.assertIn(['undo', 'Ucisz'], [list(c) for c in q['choices']])
        w.answer(q['id'], 'undo')
        self.assertEqual(self.rang, [False])  # a job too: the command may take a minute
        self.jobs.pop(0)()
        self.assertEqual((self.rang, self.trail(w)), ([False, True], ['auto', 'done', 'undone']))

    def test_a_phone_that_is_off_is_told_and_nothing_to_silence(self):
        w = self.make({'error': 'jest rozładowany'})
        self.ask(w)
        self.jobs.pop(0)()
        q = w.step()
        self.assertIn('jest rozładowany', q['note'])
        self.assertNotIn('undo', [c[0] for c in q['choices']])
        self.assertEqual(self.trail(w), ['auto', 'failed'])

    def test_without_auto_it_waits_for_the_click(self):
        w = self.make(auto_actions=[])
        q = self.ask(w)
        self.assertEqual((self.rang, q['plan']), ([], 'Głośne dzwonienie na Twój telefon, także wyciszony.'))
        w.answer(q['id'], 'yes')
        self.jobs.pop(0)()
        self.assertEqual((self.rang, self.trail(w)), ([False], ['proposed', 'yes', 'done']))

    def test_only_with_a_command_and_nothing_of_the_models(self):
        self.assertIn('find_phone', self.make().can())
        self.assertNotIn('find_phone', self.make(find_phone_command=[]).can())
        self.assertEqual(actions.check({'kind': 'find_phone', 'text': 'rm', 'more': 'x'}, NOON),
                         ({'kind': 'find_phone', 'text': 'telefon właściciela'}, None))
        self.assertIsNone(actions.check({'kind': 'find_phone'}, NOON, kinds=['remind'])[0])
        self.assertIn('kind "find_phone"', talk.system('Kim jestem.', kinds=['find_phone']))
        self.assertIn('kind "find_phone"', phone.home_rules(['find_phone']))

    def test_phone_and_station_ring_at_once_and_undo_silences(self):
        for role in ('phone', 'stacja'):
            w = self.make()
            p = phone.Phone(w.sec, None, log=lambda s: None, wise=w, clock=lambda: NOON)
            staged, done = p._handle_home_actions([{'kind': 'find_phone', 'text': 'telefon'}], NOON, role=role)
            self.assertEqual((staged, self.rang), ([], [False]), role)
            self.assertTrue(done[0]['ok'] and done[0]['canUndo'])
            self.assertTrue(p.undo({'id': done[0]['id']}, role=role)['ok'])
            self.assertEqual(self.rang, [False, True])


if __name__ == '__main__':
    unittest.main()
