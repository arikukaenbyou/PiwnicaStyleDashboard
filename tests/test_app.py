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
        d.voice, d.voice_on, d.said_aloud, d.in_game = None, False, None, False
        d.voice_asks, d.asked_aloud = True, {}
        d.mic = d.stt = d.mic_error = None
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

    def test_open_goes_to_the_t3_app_not_the_browser(self):
        d = self.d
        self.wise.answer = lambda qid, choice: [('open', 'https://app.t3.codes/threads/e/t')]
        for handler, link in ((object(), 't3code://threads/e/t'), (None, 'https://app.t3.codes/threads/e/t')):
            gio = SimpleNamespace(AppInfo=SimpleNamespace(get_default_for_uri_scheme=lambda scheme, h=handler: h))
            with mock.patch.object(app, 'Gio', gio):
                d.on_answer('t3:t#1', 'open')
            self.assertEqual(self.spawned.pop(), ['xdg-open', link])

    def test_an_answer_is_read_aloud_once_and_a_click_stops_it(self):
        d, calls = self.d, []
        d.voice = SimpleNamespace(**{k: (lambda *a, k=k: calls.append((k, *a))) for k in ('wake', 'say', 'hush', 'release', 'close')},
                                  error=None)
        talk.request_wake()  # the box has opened
        d.hear()
        d.hear()
        self.assertEqual(calls, [('wake',)])
        calls.clear()
        talk.request_say('co tam?')
        d.hear()
        self.assertEqual(calls, [('wake',)])
        self.jobs.pop()()
        d.tick()
        d.tick()
        self.assertEqual(calls[1:], [('say', 'Hej.')])
        d.on_answer(self.wise.step()['id'], 'ok')
        self.assertEqual(calls[2:], [('hush',)])
        d.playing = lambda: True
        d.tick()
        d.tick()
        self.assertEqual(calls[3:], [('release',)])  # the graphics card back, once a game
        d.voice.error = 'no pw-play or paplay'
        self.assertEqual(d.status()['error'], 'voice: no pw-play or paplay')

    def test_a_game_gets_the_memory_of_the_speech_recognition_back_without_her_voice_too(self):
        d, freed, game = self.d, [], [True]
        d.voice, d.stt, d.playing = None, SimpleNamespace(release=lambda: freed.append(1)), lambda: game[0]
        d.tick()
        d.tick()
        self.assertEqual((freed, self.wise.game), ([1], True))

    def with_mic(self, **switch):
        d, state = self.d, dict({'mic': True, 'game': False, 'stt': True, 'says': None}, **switch)
        d.stt = SimpleNamespace(release=lambda: None, available=lambda: state['stt'])
        d.mic = SimpleNamespace(on=None, question=lambda: state['says'], trouble=lambda: state.get('trouble'))
        d.mic.enable = lambda on: setattr(d.mic, 'on', on)
        d.playing = lambda: state['game']
        p = mock.patch.object(app.config_mod, 'read_value', lambda path, sec, key, default=None: state.get(key, default))
        p.start()
        self.addCleanup(p.stop)
        return state

    def test_the_microphone_key_is_taken_only_while_she_may_listen(self):
        d, state = self.d, self.with_mic()
        for change, on in (({}, True), ({'mic': False}, False), ({'mic': True}, True), ({'game': True}, False),
                           ({'game': False}, True), ({'stt': False}, False), ({'stt': True}, True)):
            state.update(change)
            d.tick()
            self.assertEqual(d.mic.on, on, change)
        state['stt'] = False
        with contextlib.redirect_stdout(io.StringIO()) as out:
            d.tick()
            d.tick()
        self.assertEqual(out.getvalue().count('no microphone'), 1)  # said once, and it stays in the status
        self.assertIn('stt_python', d.status()['error'])
        state['stt'] = True
        d.tick()
        self.assertIsNone(d.status()['error'])
        d.mascot.paused = True  # hidden: nothing would show that the microphone is open
        d.tick()
        self.assertFalse(d.mic.on)

    def test_what_the_microphone_says_stands_over_a_question_that_is_back_afterwards(self):
        d, m, state = self.d, self.d.mascot, self.with_mic()
        self.wise.test('Test?')
        d.tick()
        state['says'] = {'id': 'mic#1', 'head': 'Mikrofon', 'text': 'Słucham…'}
        d.refresh()
        state['says'] = None
        d.refresh()
        self.assertEqual([t for _, t in m.asked], ['Test?', 'Słucham…', 'Test?'])
        state['trouble'] = 'Nie mogę otworzyć mikrofonu.'
        self.assertEqual(d.status()['error'], 'mic: Nie mogę otworzyć mikrofonu.')

    def test_her_answer_that_comes_while_the_owner_speaks_is_in_sight_and_still_hers_afterwards(self):
        d, m, state = self.d, self.d.mascot, self.with_mic()
        d.take_in(['co mam dziś?'])
        state['says'] = {'id': 'mic#1', 'head': 'Mikrofon', 'text': 'Słucham…', 'wait': True}
        d.refresh()
        self.jobs.pop()()  # the answer
        d.refresh()
        state['says'] = None  # Esc
        d.refresh()
        self.assertEqual(m.asked[-3:], [('Mikrofon', 'Słucham…'), ('Mikrofon: Słucham…', 'Hej.'), ('Ty: co mam dziś?', 'Hej.')])
        self.assertEqual(len(m.played), 1)

    def test_spoken_words_go_the_way_of_typed_ones_and_she_is_quiet_while_the_owner_speaks(self):
        d, calls = self.d, []
        self.with_mic()
        d.voice = SimpleNamespace(wake=lambda: calls.append('wake'), say=calls.append, hush=lambda: None, allowed=lambda: True)
        self.assertIs(d.listen(), False)  # once, GLib.idle_add would call it again
        self.assertEqual(calls, ['wake'])
        self.assertIs(d.take_in(['co mam dziś?']), False)
        self.assertEqual(d.mascot.asked, [('Ty: co mam dziś?', '…')])
        self.jobs.pop()()
        d.tick()
        self.assertEqual((d.mascot.asked[-1], calls), (('Ty: co mam dziś?', 'Hej.'), ['wake', 'wake', 'Hej.']))

    def test_a_question_is_read_once_and_only_to_somebody(self):
        d, said, idle = self.d, [], [600]
        d.voice = SimpleNamespace(say=said.append, allowed=lambda: d.allowed, hush=lambda: None)
        d.allowed = True
        q = {'id': 't3:a#1', 'key': 't3:a', 'sig': 'run1', 'kind': 't3', 'head': 'Pytanie', 'text': 'Wątek czeka.'}
        with mock.patch.object(app, 'idle_seconds', lambda: idle[0]):
            d.show(q)
            self.assertEqual(said, [])  # an empty room
            idle[0] = 1
            d.allowed = False  # a game
            d.show(q)
            d.allowed = True
            d.show(q)
            d.show(q)
            d.show(dict(q, id='t3:a#2'))  # back after an hour
            self.assertEqual(said, ['Wątek czeka.'])
            d.show(dict(q, sig='run2', text='Czeka znowu.'))
            idle[0] = None  # X cannot tell
            d.show(dict(q, key='due:1', text='Termin.'))
            idle[0] = 600
            d.show(dict(q, key='remind:1', kind='remind', text='Pranie.'))
            self.assertEqual(said[1:], ['Czeka znowu.', 'Termin.', 'Pranie.'])
            d.voice_asks = False
            d.show(dict(q, key='due:2'))
            self.assertEqual(len(said), 4)

    def test_short_say_and_voice_asks_kind_filter_work_live(self):
        d, said = self.d, []
        d.voice = SimpleNamespace(say=said.append, allowed=lambda: True, hush=lambda: None)
        d.config_path = os.path.join(self.dir, 'c.toml')
        with open(d.config_path, 'w') as f:
            f.write('[wise_one]\nvoice_asks = ["t3", "daily"]\n')
        with mock.patch.object(app, 'idle_seconds', lambda: 0):
            d.show({'id': 't3:1#1', 'key': 't3:1', 'sig': 'r1', 'kind': 't3', 'head': 'Decyzja w T3',
                    'text': 'Przerywam (Firefox). Długi tytuł.', 'say': 'Projekt afterlife: czeka na Twoją odpowiedź.'})
            d.show({'id': 'due:1#2', 'key': 'due:1', 'sig': '10', 'kind': 'due', 'head': 'Termin',
                    'text': '#1 Zadanie', 'say': 'Zbliża się termin: Zadanie.'})
            d.talk = None  # mood on daily must not fail when talk is off
            d.show({'id': 'daily:1#3', 'key': 'daily:1', 'sig': '2027-01-15', 'kind': 'daily',
                    'head': 'Plan na dziś', 'text': 'Linia 1\nLinia 2', 'say': 'Plan na dziś.', 'mood': 'happy'})
        self.assertEqual(said, ['Projekt afterlife: czeka na Twoją odpowiedź.', 'Plan na dziś.'])

    def test_the_voice_switch_works_without_a_restart_and_never_over_a_game(self):
        d = self.d
        d.config_path = os.path.join(self.dir, 'c.toml')
        for text, on in (('[wise_one]\nvoice = true\n', True), ('[wise_one]\nvoice = false\n', False), ('', False)):
            with open(d.config_path, 'w') as f:
                f.write(text)
            self.assertEqual(d.may_speak(), on)
        with open(d.config_path, 'w') as f:
            f.write('[wise_one]\nvoice = true\n')
        d.game = lambda: True
        self.assertFalse(d.may_speak())

    def test_a_proposal_shows_and_its_click_does_it(self):
        d, m = self.d, self.d.mascot
        self.wise.talker = lambda text, now: {'text': 'Przypomnieć?', 'mood': 'happy', 'error': None,
                                              'action': {'kind': 'remind', 'text': 'pranie', 'at': '+1h'}}
        self.wise.said('przypomnij mi za godzinę o praniu')
        self.jobs.pop()()
        d.tick()
        q = self.wise.step()
        self.assertIn('pranie', q['plan'])
        self.assertEqual(self.wise.st['reminders'], [])
        d.on_answer(q['id'], 'yes')
        self.assertEqual([r['text'] for r in self.wise.st['reminders']], ['pranie'])
        self.assertIn('Zapisane', m.asked[-1][1])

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

    def test_she_is_told_what_is_true_now_also_while_her_questions_wait(self):
        d, m = self.d, self.d.mascot
        d.game = d.playing = lambda: True
        d.t3 = SimpleNamespace(sample=lambda: {'items': [], 'working': 2})
        d.limits = lambda: [{'label': 'week', 'pct': 40.0}]
        d.tick()  # a game: an answer to what the owner writes now says so, and counts the threads of this minute
        self.assertEqual((self.wise.game, self.wise.t3, self.wise.limits, m.asked),
                         (True, {'items': [], 'working': 2}, [{'label': 'week', 'pct': 40.0}], []))
        d.playing = lambda: False
        m.paused = True
        d.tick()  # hidden: the same
        self.assertEqual((self.wise.game, d.away), (False, True))
        d.talk, d.playing = None, lambda: True  # she cannot be talked to: nothing is asked of the collectors meanwhile
        d.t3 = SimpleNamespace(sample=lambda: self.fail('polled while her questions wait'))
        d.tick()
        m.paused = False
        d.tick()
        self.assertIs(self.wise.game, False)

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

    def test_watching_anime_silences_questions_and_voice_even_with_in_games(self):
        d, m, hushed = self.d, self.d.mascot, []
        d.config_path = os.path.join(self.dir, 'c.toml')
        with open(d.config_path, 'w') as f:
            f.write('[wise_one]\nvoice = true\n')
        self.wise.sec['quiet_hours'] = []
        d.ask_in_games = True
        d.ask_in_media = False
        d.watching = lambda: True
        d.voice = SimpleNamespace(hush=lambda: hushed.append('hush'), say=lambda t: self.fail('spoke during media'),
                                  allowed=lambda: d.may_speak(), release=lambda: None, wake=lambda: None, error=None)
        d.t3 = SimpleNamespace(sample=lambda: {'items': [{'id': 'th1', 'kind': 'question', 'title': 'Panel',
                                                          'project': 'P', 'path': '/r', 'link': 'https://t3/th1',
                                                          'run': 'r1', 'at': 0}]})
        self.assertFalse(d.may_speak())
        d.tick()
        d.tick()
        self.assertEqual((m.asked, hushed, self.wise.watching), ([], ['hush'], True))
        # Once done watching, voice and questions resume
        d.watching = lambda: False
        d.voice = SimpleNamespace(hush=lambda: None, say=lambda t: hushed.append(('say', t)),
                                  allowed=lambda: d.may_speak(), release=lambda: None, wake=lambda: None, error=None)
        self.assertTrue(d.may_speak())
        with mock.patch.object(app, 'idle_seconds', lambda: 1):
            self.assertEqual(d.tick(), True)
        self.assertEqual(len(m.asked), 1)
        self.assertEqual(len(hushed), 2)


@unittest.skipIf(app is None, 'python-gobject not installed')
class TestWiseOneDriverStart(unittest.TestCase):
    """The driver as the dashboard starts it: the real constructor, with the main loop's timers only noted down."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-driver-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': os.path.join(self.dir, 'run'),
                                           'XDG_STATE_HOME': os.path.join(self.dir, 'state')})
        env.start()
        self.addCleanup(env.stop)
        self.timers = []
        for name in ('timeout_add', 'timeout_add_seconds'):
            p = mock.patch.object(app.GLib, name, lambda every, fn, name=name: self.timers.append((name, every)))
            p.start()
            self.addCleanup(p.stop)

    def start(self, mascot=True, **sec):
        # context off: the X server is never asked for the window in front
        cfg = {'wise_one': dict({'t3_home': os.path.join(self.dir, 't3'), 'context': False}, **sec), '_path': '/etc/c.toml'}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            d = app.WiseOneDriver.start(cfg, FakeMascot() if mascot else None, lambda: None)
        return d, out.getvalue()

    def test_off_unless_enabled_and_never_without_the_character(self):
        self.assertEqual(self.start(), (None, ''))
        d, out = self.start(mascot=False, enabled=True)
        self.assertEqual((d, out), (None, 'piwnica-dashboard: wise one off, it needs the [mascot] character\n'))
        self.assertEqual(self.timers, [])

    def test_she_asks_and_can_be_talked_to(self):
        d, out = self.start(enabled=True)
        self.assertEqual(out, 'piwnica-dashboard: wise one on: T3 Code (no vikunja_url), talk\n')
        self.assertEqual(self.timers, [('timeout_add', 400), ('timeout_add_seconds', 2)])  # the ear and the questions
        self.assertEqual((d.mascot.on_answer, d.linked, d.config_path, d.vik), (d.on_answer, False, '/etc/c.toml', None))
        self.assertIs(d.wise.talker.__self__.memory.log.startswith(os.path.join(self.dir, 'state')), True)
        self.assertIs(d.tick(), True)  # one round of the real thing: nothing waits, nothing is shown
        self.assertIs(d.hear(), None)
        self.assertEqual((d.mascot.asked, d.mascot.unasked), ([], 1))

    def test_the_microphone_and_the_phone_share_one_model(self):
        sec = dict(enabled=True, mic=True, mic_key='<Super>m', phone_listen='127.0.0.1:0')
        with mock.patch('piwnica_dashboard.stt.Transcriber.available', lambda self: True):
            d, out = self.start(**sec)
        self.addCleanup(d.close)
        self.assertIn(', talk, phone, microphone (Super+M)\n', out)
        self.assertIs(d.phone.transcriber, d.mic.stt)
        d.tick()  # no stt_python here: no key is taken, the X server is not even asked
        self.assertIsNone(d.mic.watch.thread)

    def test_talking_can_be_left_off(self):
        d, out = self.start(enabled=True, talk=False)
        self.assertEqual(out, 'piwnica-dashboard: wise one on: T3 Code (no vikunja_url)\n')
        self.assertEqual((self.timers, d.talk, d.wise.talker), ([('timeout_add_seconds', 2)], None, None))
        self.assertIs(d.tick(), True)

    def test_her_memory_is_linked_when_the_config_says_where(self):
        token = os.path.join(self.dir, 'luneta.token')
        d, out = self.start(enabled=True, link_url='https://server.example', link_token_file=token)
        self.assertEqual(out, 'piwnica-dashboard: wise one on: T3 Code (no vikunja_url), talk, memory link\n')
        self.assertIs(d.linked, True)
        d, out = self.start(enabled=True, link_url='http://server.example')  # private talk does not go in the clear
        self.assertIn('has to be https', out)
        self.assertIn('wise one on: T3 Code (no vikunja_url), talk\n', out)
        self.assertIs(d.linked, False)


if __name__ == '__main__':
    unittest.main()
