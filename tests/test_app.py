"""app.py's timers and what the Wise One driver does with a bubble; no window is opened here."""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from piwnica_dashboard import talk, wise_one

try:
    from piwnica_dashboard import app
except ImportError:  # no python-gobject
    app = None


@unittest.skipIf(app is None, 'python-gobject not installed')
class TestSteady(unittest.TestCase):
    def test_a_timer_outlives_an_exception_and_logs_it_once(self):
        trouble = [ValueError('bad'), ValueError('bad'), None, ValueError('bad')]

        def fn():
            e = trouble.pop(0)
            if e:
                raise e
        run, out = app.steady(fn, 'anvil'), io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual([run() for _ in range(4)], [True] * 4)
        self.assertEqual(out.getvalue().splitlines(), ['piwnica-dashboard: anvil failed: ValueError: bad'] * 2)


class FakeMascot:
    def __init__(self):
        self.ready, self.paused = True, False
        self.can = {'motions': ['laughing'], 'emotes': ['amused', 'happy']}
        self.asked, self.played, self.unasked = [], [], 0

    def ask(self, q):
        self.asked.append((q['head'], q['text']))

    def unask(self):
        self.unasked += 1

    def react(self, names):
        self.played.append(names)


@unittest.skipIf(app is None, 'python-gobject not installed')
class TestWiseOneDriver(unittest.TestCase):
    """The driver without its timers and collectors: what was said goes in, the bubble and the mood come out."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-driver-')
        env = mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': os.path.join(self.dir, 'run')})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.jobs, self.spawned = [], []
        self.wise = wise_one.WiseOne({}, path=os.path.join(self.dir, 'wise-one.json'), log=lambda s: None,
                                     spawn=self.jobs.append, front=lambda: None,
                                     talker=lambda text, now: {'text': 'Hej.', 'mood': 'amused', 'error': None})
        d = self.d = object.__new__(app.WiseOneDriver)
        d.mod, d.talk, d.wise, d.mascot = wise_one, talk, self.wise, FakeMascot()
        d.moods, d.reacted, d.away, d.ask_in_games, d.config_path = {}, None, False, False, '/etc/c.toml'
        d.t3, d.vik = SimpleNamespace(sample=lambda: {}), None
        d.limits, d.playing, d.game = lambda: None, lambda: False, lambda: False
        d.spawn = lambda cmd, trouble: self.spawned.append(cmd)

    def test_what_was_said_shows_at_once_and_her_answer_comes_with_its_mood(self):
        d, m = self.d, self.d.mascot
        d.hear()
        self.assertEqual(m.asked, [])  # nothing was said: one directory listing, nothing else
        talk.request_say('co tam?')
        d.hear()
        self.assertEqual((m.asked, m.played), ([('Ty: co tam?', '…')], []))
        self.jobs.pop()()
        self.assertIs(d.refresh(), False)  # an idle callback: once
        self.assertEqual((m.asked[-1], m.played), (('Ty: co tam?', 'Hej.'), [['laughing', 'amused']]))
        d.tick()
        d.tick()
        self.assertEqual(m.played, [['laughing', 'amused']])  # the mood plays once, however long the answer stands

    def test_the_moods_of_the_config_and_no_mood_for_a_question(self):
        d, m = self.d, self.d.mascot
        d.moods = {'amused': ['happy']}
        d.show({'id': 'talk#1', 'head': 'Ty: hej', 'text': 'Hej.', 'mood': 'amused'})
        d.show({'id': 't3:a#2', 'head': 'Decyzja w T3', 'text': '…'})
        d.show(None)
        self.assertEqual((m.played, len(m.asked), m.unasked), ([['happy']], 2, 1))

    def test_reply_opens_the_box_and_leaves_her_answer_ok_closes_it(self):
        d, m = self.d, self.d.mascot
        self.wise.said('hej')
        self.jobs.pop()()
        q = self.wise.step()
        d.on_answer(q['id'], 'reply')
        self.assertEqual(self.spawned, [[sys.executable, '-m', 'piwnica_dashboard', '--config', '/etc/c.toml', 'talk']])
        self.assertEqual((m.unasked, self.wise.step()), (0, q))
        d.on_answer(q['id'], 'ok')
        self.assertEqual((m.unasked, len(self.spawned)), (2, 1))  # closed by the click and by the tick after it

    def test_said_while_she_is_hidden_is_answered_when_she_is_back(self):
        d, m = self.d, self.d.mascot
        m.paused = True
        talk.request_say('jesteś?')
        d.hear()
        self.jobs.pop()()
        d.refresh()
        self.assertEqual(m.asked, [])
        m.paused = False
        d.tick()
        self.assertEqual((m.asked, m.played), ([('Ty: jesteś?', 'Hej.')], [['laughing', 'amused']]))

    def test_during_a_game_only_what_the_owner_asked_for_shows(self):
        d, m = self.d, self.d.mascot
        d.game = lambda: True
        self.wise.feed(t3={'items': [{'id': 'th1', 'kind': 'question', 'title': 'Panel', 'project': 'P', 'path': '/r',
                                      'link': 'https://t3/th1', 'run': 'r1', 'at': 0}]})
        d.tick()
        self.assertEqual(m.asked, [])
        talk.request_say('gram, ale powiedz')
        d.hear()
        self.assertEqual(m.asked, [('Ty: gram, ale powiedz', '…')])


if __name__ == '__main__':
    unittest.main()
