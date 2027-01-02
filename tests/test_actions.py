"""actions.py and what wise_one.py does with it: a proposal is checked, shown in full, and done only after a
click. Nothing of the machine is touched: Vikunja and T3 Code are fakes, the files live in a temp dir."""
import json
import os
import shutil
import stat
import tempfile
import time
import unittest
from types import SimpleNamespace

from piwnica_dashboard import actions, talk, when
from piwnica_dashboard import wise_one as wo

NOON = time.mktime((2027, 1, 15, 12, 0, 0, 0, 0, -1))  # a Friday, local time
PROJECTS = {'Inbox': 1, 'Luneta': 15}
REPOS = {'Luneta': '/repos/Luneta', 'piwnica': '/repos/piwnica'}


def check(raw, **kw):
    return actions.check(raw, NOON, **dict({'projects': PROJECTS, 'repos': REPOS, 'inbox': 'Inbox'}, **kw))


class TestTimes(unittest.TestCase):
    def test_a_full_date_or_a_slot(self):
        at = lambda *t: time.mktime((*t, 0, 0, 0, -1))  # noqa: E731
        self.assertEqual(when.read_time('2027-01-15 18:30', NOON), at(2027, 1, 15, 18, 30))
        self.assertEqual(when.read_time('2027-07-01T08:05:00', NOON), at(2027, 7, 1, 8, 5))  # summer time
        self.assertEqual(when.read_time('+20m', NOON), NOON + 1200)
        self.assertEqual(when.read_time('jutro 9:00', NOON), NOON + 21 * 3600)
        for odd in ('2027-02-30 10:00', '2027-01-15 25:00', '2027-01-15', 'wieczorem', '', None, 7, '99999-01-01 10:00'):
            self.assertIsNone(when.read_time(odd, NOON), odd)


class TestCheck(unittest.TestCase):
    def test_a_reminder(self):
        a, why = check({'kind': 'remind', 'text': ' wyjmij  pranie\n', 'at': '2027-01-15 18:30', 'repo': 'x', 'path': '/etc'})
        self.assertEqual((a, why), ({'kind': 'remind', 'text': 'wyjmij pranie', 'at': NOON + 6.5 * 3600}, None))
        self.assertEqual(actions.details(a, NOON), 'Przypomnienie dziś 18:30:\nwyjmij pranie')

    def test_a_time_that_cannot_be_kept(self):
        def why(at):
            return check({'kind': 'remind', 'text': 'x', 'at': at})[1]
        self.assertEqual(why('2027-01-15 10:00'), 'ta pora już minęła (dziś 10:00)')
        self.assertEqual(why('2029-01-15 10:00'), 'to dalej niż rok od dziś')
        self.assertEqual(why('+' + '9' * 38 + 'h'), 'to dalej niż rok od dziś')
        self.assertEqual(why('po obiedzie'), 'nie rozumiem pory „po obiedzie”')
        self.assertEqual(check({'kind': 'remind', 'text': 'x'})[1], 'nie rozumiem pory')
        self.assertEqual(check({'kind': 'remind', 'text': 'x', 'at': '2027-01-15 11:59'})[0]['at'], NOON)  # the minute just gone

    def test_a_task_goes_to_a_known_project_or_the_inbox(self):
        a, _ = check({'kind': 'task', 'text': 'Napraw HUD', 'more': 'raz\n\n  dwa ', 'project': 'luneta'})
        self.assertEqual(a, {'kind': 'task', 'text': 'Napraw HUD', 'more': 'raz\ndwa', 'project': 'Luneta', 'project_id': 15})
        self.assertEqual(actions.details(a, NOON), 'Nowe zadanie w Vikunji, projekt „Luneta”:\nNapraw HUD\nOpis: raz\ndwa'
                         '\n(z dopiskiem, że dodała je Wise One z pulpitu)')
        a, _ = check({'kind': 'task', 'text': 'x', 'project': 'wymyślony', 'project_id': 99})
        self.assertEqual((a['project'], a['project_id']), ('Inbox', 1))
        self.assertEqual(check({'kind': 'task', 'text': 'x'}, inbox='Brak')[1], 'nie znam projektu „Brak” w Vikunji')

    def test_a_thread_needs_a_known_repo_and_shows_the_whole_order(self):
        a, _ = check({'kind': 'thread', 'text': 'README', 'more': 'Popraw README.', 'repo': 'LUNETA', 'path': '/etc', 'model': 'gpt'})
        self.assertEqual(a, {'kind': 'thread', 'text': 'README', 'more': 'Popraw README.', 'repo': 'Luneta',
                             'path': '/repos/Luneta', 'model': 'sonnet'})
        self.assertEqual(actions.details(a, NOON, 'Sonnet 5.6', 'Uwaga.'),
                         'Wątek w T3 Code, repo „Luneta”, Sonnet 5.6, od razu:\nREADME\nPolecenie: Popraw README.'
                         '\n(i stałe zasady: krótki plan, testy, commit; bez pusha i PR bez „go”)\nUwaga.')
        a, _ = check({'kind': 'thread', 'text': 'README', 'repo': 'piwnica', 'at': '20:00', 'model': 'opus'})
        self.assertEqual((a['more'], a['model'], a['at']), ('README', 'opus', NOON + 8 * 3600))
        self.assertTrue(actions.details(a, NOON).startswith('Wątek w T3 Code, repo „piwnica”, opus, start dziś 20:00:\nREADME\n(i'))
        self.assertEqual(check({'kind': 'thread', 'text': 'x', 'repo': '../etc'})[1], 'nie znam repo „../etc”')
        self.assertEqual(check({'kind': 'thread', 'text': 'x'})[1], 'nie wiem, w którym repo')

    def test_nonsense_and_what_is_switched_off(self):
        for raw in (None, 'remind', [], {}, {'kind': 'rm'}, {'kind': ['remind']}, {'kind': 'remind'},
                    {'kind': 'remind', 'text': ['x'], 'at': '+1h'}, {'kind': 'task', 'text': '\u200b\u202e'}):
            a, why = check(raw)
            self.assertIsNone(a, raw)
            self.assertTrue(why)
        self.assertIn('wyłączone', check({'kind': 'task', 'text': 'x'}, kinds=['remind'])[1])

    def test_text_that_hides_or_turns_around_is_shown_as_it_is(self):
        self.assertEqual(actions.clean('a\u202eb\u200bc\x07 d\u2028e', 50), 'abc d e')
        self.assertEqual(actions.clean('x' * 300, 200), 'x' * 199 + '…')
        a, _ = check({'kind': 'thread', 'text': 't', 'more': 'y' * 5000, 'repo': 'Luneta'})
        self.assertIn(a['more'], actions.details(a, NOON))  # what is sent is what was shown, cut or not
        self.assertEqual(len(a['more']), actions.MORE_MAX)

    def test_the_year_is_said_when_it_is_another_one(self):
        self.assertEqual(actions.when_exactly(NOON + 300 * 86400, NOON), when.fmt_when(NOON + 300 * 86400, NOON))
        self.assertEqual(actions.when_exactly(NOON + 360 * 86400, NOON), 'pon 10.01.2028 12:00')


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-actions-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.file = os.path.join(self.dir, 'state', 'wise-one-actions.jsonl')


class TestJournal(Tmp):
    def test_what_became_of_each_proposal(self):
        j = actions.Journal(self.file)
        self.assertEqual((j.tail(), actions.lines(j, NOON)), ([], []))
        j.add('proposed', 'a', NOON - 90000, kind='remind', text='stare')
        j.add('proposed', 'b', NOON - 60, kind='remind', text='pranie', due=NOON + 3600)
        j.add('proposed', 'c', NOON - 50, kind='task', text='HUD')
        j.add('yes', 'b', NOON - 40, kind='remind')
        j.add('done', 'b', NOON - 40, kind='remind')
        with open(self.file, 'a') as f:
            f.write('{"id": 3}\nzepsuta\n')
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        self.assertEqual(actions.lines(j, NOON), [
            'Twoje ostatnie propozycje i co się z nimi stało:', '- Przypomnienie „pranie” (dziś 13:00): zrobione',
            '- Zadanie w Vikunji „HUD”: czeka na kliknięcie'])
        self.assertEqual(j.cut_short(), [])
        j.add('yes', 'c', NOON, kind='task', text='HUD')
        self.assertEqual(j.cut_short(), [('c', 'HUD')])

    def test_a_long_journal_keeps_its_newer_half(self):
        j = actions.Journal(self.file, keep_bytes=2000)
        for i in range(60):
            j.add('proposed', str(i), NOON + i, kind='remind', text='x')
        self.assertLessEqual(os.path.getsize(self.file), 2000)
        self.assertEqual(j.tail()[-1]['id'], '59')


class TestDoing(Tmp):
    """From the answer with a proposal to what comes of it."""

    def setUp(self):
        super().setUp()
        self.now = NOON
        self.made, self.launched, self.jobs = [], [], []
        self.made_result, self.launch_result = {'id': 77, 'link': 'https://v/tasks/77'}, {'thread': 'th9'}
        self.repos = os.path.join(self.dir, 'repos')
        os.makedirs(os.path.join(self.repos, 'Luneta', '.git'))
        os.makedirs(os.path.join(self.repos, 'Luneta-worktree'))
        with open(os.path.join(self.repos, 'Luneta-worktree', '.git'), 'w') as f:
            f.write('gitdir: x')
        self.action = {'kind': 'remind', 'text': 'pranie', 'at': '+1h'}

    def make(self, **sec):
        def tasker(a):
            self.made.append(a)
            if isinstance(self.made_result, Exception):
                raise self.made_result
            return self.made_result

        w = wo.WiseOne(dict({'repos_dir': self.repos, 'vikunja_url': 'https://v'}, **sec),
                       path=os.path.join(self.dir, 'state', 'wise-one.json'), clock=lambda: self.now, log=lambda s: None,
                       spawn=self.jobs.append, front=lambda: None, tasker=tasker,
                       talker=lambda text, now: {'text': 'Proponuję.', 'mood': 'happy', 'error': None, 'action': self.action},
                       launcher=lambda s, spec, why: (self.launched.append((dict(s), spec['model'])), self.launch_result)[1])
        w.feed(t3={'items': [], 'link_base': 'https://t3'}, vik={'due': [], 'candidates': [], 'projects': PROJECTS, 'error': None})
        return w

    def ask(self, w, action=None):
        self.action = action or self.action
        w.said('zrób to')
        self.jobs.pop()()
        return w.step()

    def trail(self):
        return [d['what'] for d in actions.Journal(self.file).tail()]

    def test_nothing_is_done_before_the_click_and_no_lets_it_go(self):
        w = self.make()
        q = self.ask(w)
        self.assertEqual((q['text'], q['plan']), ('Proponuję.', 'Przypomnienie dziś 13:00:\npranie'))
        self.assertEqual(q['choices'], [['yes', 'Tak'], ['no', 'Nie'], ['reply', 'Odpowiedz']])
        self.assertEqual((w.st['reminders'], self.trail()), ([], ['proposed']))
        self.assertEqual(w.answer(q['id'], 'no'), [])
        self.assertEqual((w.st['reminders'], w.step(), self.trail()), ([], None, ['proposed', 'no']))
        self.assertEqual(w.answer(q['id'], 'yes'), [])  # a click that comes late finds nothing
        self.assertEqual(w.st['reminders'], [])

    def test_silence_and_the_next_sentence_let_it_go(self):
        w = self.make()
        self.ask(w)
        self.now += 181
        self.assertIsNotNone(w.step().get('action'))  # as long as on the phone: he may be reading, or away for a tea
        self.now += wo.PROPOSAL_SHOW - 180
        self.assertIsNone(w.step())
        self.assertEqual(self.trail(), ['proposed', 'expired'])
        q = self.ask(w)
        self.assertEqual(w.answer(q['id'], 'reply'), [('talk', None)])
        self.assertIs(w.step(), q)  # still there to be clicked while he writes
        w.said('jednak nie')
        self.assertEqual(self.trail()[2:], ['proposed', 'replaced'])
        self.assertEqual(w.answer(q['id'], 'yes'), [])
        self.assertEqual(w.st['reminders'], [])

    def test_a_reminder_does_not_wait_for_a_proposal_nobody_clicks(self):
        for look in ('step', 'owner_question'):
            w = self.make()
            w.st['reminders'] = [{'id': 'r1', 'text': 'pociąg', 'at': self.now + 60, 'set': self.now}]
            self.ask(w)
            self.now += 170
            self.assertEqual(getattr(w, look)()['kind'], 'talk', look)  # those few minutes a conversation has for itself
            self.now += 20
            self.assertEqual(getattr(w, look)()['kind'], 'remind', look)
            self.assertEqual(self.trail()[-1], 'expired')
            w.st['reminders'] = []
            w.save()

    def test_she_is_told_why_it_did_not_work_and_the_number_of_a_task(self):
        w = self.make(auto_actions=['task'])
        self.made_result = {'error': 'HTTP 403 Forbidden'}
        for want in ('nie udało się (HTTP 403 Forbidden)', 'nie wiadomo, czy się udało (TimeoutError)', 'zrobione, #77'):
            self.ask(w, {'kind': 'task', 'text': 'x', 'more': 'opis', 'project': 'Luneta'})
            self.jobs.pop()()
            self.assertEqual(w.choices(self.now)[-1], f'- Zadanie w Vikunji „x”: {want}')
            self.made_result = {'error': 'TimeoutError', 'unsure': True} if 'HTTP' in want else {'id': 77, 'link': 'l'}
            self.now += 1
        first = actions.Journal(self.file).tail()[0]
        self.assertEqual((first['what'], first['more'], first['project']), ('auto', 'opis', 'Luneta'))

    def test_what_happens_at_once_is_said_as_it_is_set(self):
        self.assertIn('Od razu, zwykle z „Cofnij”: light. Dopiero po kliknięciu „Tak”: thread.', actions.rule(['light', 'thread'], ['light']))
        self.assertNotIn('Od razu', actions.rule(['light', 'thread']))
        self.assertNotIn('Dopiero po', actions.rule(['light'], ['light']))

    def test_a_reminder_survives_a_restart_and_shows_in_the_quiet_hours_and_during_a_game(self):
        w = self.make(quiet_hours=[0, 24])
        q = self.ask(w)
        w.answer(q['id'], 'yes')
        self.assertEqual((w.step()['head'], w.step()['text']), ('Przypomnienie', 'Zapisane. Przypomnę na pulpicie dziś 13:00.'))
        self.assertEqual(self.trail(), ['proposed', 'yes', 'done'])
        self.now += 3599
        w = self.make(quiet_hours=[0, 24])
        self.assertIsNone(w.step())
        self.assertIsNone(w.owner_question())
        self.now += 1
        q = w.owner_question()  # a game is on
        self.assertEqual((q['kind'], q['head'], q['text']), ('remind', 'Przypomnienie', 'pranie'))
        self.now += 7200
        self.assertIs(w.step(), q)  # it stays until it is clicked
        w.answer(q['id'], 'in:600')
        self.assertIsNone(w.step())
        self.now += 600 + 300
        q = w.step()
        self.assertEqual(q['text'], 'Miałam przypomnieć dziś 15:10:\npranie')
        w.answer(q['id'], 'ok')
        self.assertEqual((w.st['reminders'], w.step(), self.make().st['reminders']), ([], None, []))

    def test_a_reminder_takes_the_place_of_a_question_but_not_of_a_conversation(self):
        w = self.make(ask_every=0)
        w.answer(self.ask(w)['id'], 'yes')
        self.now += 3500
        w.feed(t3={'items': [{'id': 'th1', 'kind': 'question', 'title': 'P', 'project': 'x', 'path': '/r', 'link': 'l', 'run': 'r'}]})
        self.assertEqual(w.step()['kind'], 't3')
        w.said('hej')
        self.now += 100
        self.assertTrue(w.step()['wait'])
        self.action = None
        self.jobs.pop()()
        self.assertEqual(w.step()['kind'], 'talk')
        w.answer(w.step()['id'], 'ok')
        q = w.step()
        self.assertEqual(q['kind'], 'remind')
        w.answer(q['id'], 'ok')
        self.assertEqual(w.step()['kind'], 't3')  # not lost, only later
        w.st['reminders'].append({'id': 'x', 'text': 'y', 'at': self.now, 'set': 0})
        self.assertEqual(w.step()['kind'], 'remind')

    def test_a_task_is_added_once_and_the_answer_says_where(self):
        w = self.make()
        q = self.ask(w, {'kind': 'task', 'text': 'Napraw HUD', 'project': 'Luneta'})
        self.assertEqual(self.made, [])
        w.answer(q['id'], 'yes')
        self.assertEqual((w.step()['text'], w.step()['wait']), ('Dodaję do Vikunji…', True))
        w.answer(q['id'], 'yes')  # a double click
        self.jobs.pop()()
        self.assertEqual(([(a['text'], a['project_id']) for a in self.made], self.jobs), ([('Napraw HUD', 15)], []))
        q = w.step()
        self.assertEqual((q['text'], q['choices']), ('Dodane: #77 „Napraw HUD” (Luneta).', [['open', 'Otwórz'], ['ok', 'OK']]))
        self.assertEqual(w.answer(q['id'], 'open'), [('open', 'https://v/tasks/77')])
        last = actions.Journal(self.file).tail()[-1]
        self.assertEqual((self.trail(), last['task']), (['proposed', 'yes', 'done'], 77))

    def test_a_task_that_failed_says_so_and_an_unsure_one_asks_to_look(self):
        w = self.make()
        self.made_result = {'error': 'HTTP 403 Forbidden'}
        w.answer(self.ask(w, {'kind': 'task', 'text': 'x'})['id'], 'yes')
        self.jobs.pop()()
        q = w.step()
        self.assertEqual((q['text'], q['mood']), ('Nie udało się dodać „x”: HTTP 403 Forbidden.', 'worried'))
        self.made_result = RuntimeError('ups')
        w.answer(self.ask(w)['id'], 'yes')
        self.jobs.pop()()
        self.assertIn('sprawdź w Vikunji', w.step()['text'])
        self.assertEqual(self.trail(), ['proposed', 'yes', 'failed', 'proposed', 'yes', 'unknown'])

    def test_what_comes_while_he_talks_on_is_a_note(self):
        w = self.make(ask_every=0)
        w.answer(self.ask(w, {'kind': 'task', 'text': 'x'})['id'], 'yes')
        adding = self.jobs.pop()
        w.said('co tam?')
        adding()
        self.assertTrue(w.step()['wait'])  # her thinking is not interrupted
        self.action = None
        self.jobs.pop()()
        w.answer(w.step()['id'], 'ok')
        q = w.step()
        self.assertEqual((q['kind'], q['text'], q['link']), ('note', 'Dodane: #77 „x” (Inbox).', 'https://v/tasks/77'))

    def test_a_task_the_dashboard_was_stopped_in_is_told_after_the_restart_not_sent_again(self):
        w = self.make()
        w.answer(self.ask(w, {'kind': 'task', 'text': 'x'})['id'], 'yes')
        self.now += 200
        w = self.make()
        w.recover()
        self.assertIn('Sprawdź w Vikunji', w.step()['text'])
        self.assertEqual((self.made, self.trail()), ([], ['proposed', 'yes', 'unknown']))
        w.recover()
        self.assertEqual(len(w.st['notes']), 1)

    def test_a_start_nobody_is_sure_of_is_not_written_down_as_failed(self):
        w = self.make()
        self.launch_result = {'error': 'TimeoutExpired: 120 s', 'unsure': True}
        q = self.ask(w, {'kind': 'thread', 'repo': 'luneta', 'model': 'sonnet', 'text': 'Popraw', 'more': 'Popraw testy.'})
        w.answer(q['id'], next(c[0] for c in q['choices'] if c[0].startswith('model:') or c[0] == 'yes'))
        w.step()
        while self.jobs:
            self.jobs.pop()()
        self.assertEqual(self.trail()[-1], 'unknown')
        self.assertIn('nie wiadomo, czy się udało (TimeoutExpired: 120 s)', '\n'.join(actions.lines(w.journal, w.clock())))

    def test_an_order_starts_a_thread_on_the_model_that_was_picked(self):
        w = self.make()
        w.limits = [{'label': 'week', 'pct': 95.0}]
        q = self.ask(w, {'kind': 'thread', 'text': 'README', 'more': 'Popraw README.', 'repo': 'luneta'})
        self.assertIn('Sonnet 5.6, od razu:\nREADME\nPolecenie: Popraw README.\n(i stałe zasady', q['plan'])
        self.assertIn('\nUwaga: limit tygodnia jest zużyty w 95%.', q['plan'])
        self.assertIn(['model:opus', 'Opus 5.6 zamiast'], q['choices'])
        w.answer(q['id'], 'model:opus')
        q2 = w.step()
        self.assertIn('Opus 5.6, od razu', q2['plan'])
        self.assertNotIn('mood', q2)  # she does not nod again
        self.assertEqual(self.launched, [])
        w.answer(q2['id'], 'yes')  # he was told about the limit: not asked again
        self.assertEqual(w.step()['text'], 'Odpalam wątek…')
        self.jobs.pop()()
        (s, model), = self.launched
        self.assertEqual((s['id'], s['path'], s['order'], model),
                         ('polecenie-20270115-120000-2', os.path.join(self.repos, 'Luneta'), 'Popraw README.', 'claude-opus-5-6'))
        q = w.step()
        self.assertEqual((q['text'], q['link']), ('„README” robi Opus 5.6 w T3 Code.', 'https://t3/th9'))
        self.assertEqual((w.st['scheduled'], self.trail()), ([], ['proposed', 'model', 'yes', 'done']))
        cmd = wo.start_command('t3', s, w.models['opus'], 'origin/main')
        self.assertEqual((cmd[cmd.index('--title') + 1], cmd[cmd.index('--branch') + 1]),
                         ('README', 'wise-one/polecenie-20270115-120000-2'))
        text = wo.brief(s, 'Opus 5.6', '')
        self.assertTrue(text.startswith('README\n'))
        self.assertIn('\nPopraw README.\n', text)
        self.assertIn('Bez pusha', text)
        self.assertNotIn('Vikunj', text)

    def test_an_order_for_later_waits_and_can_be_called_off(self):
        w = self.make()
        order = {'kind': 'thread', 'text': 'README', 'repo': 'Luneta', 'at': '20:00'}
        w.answer(self.ask(w, order)['id'], 'yes')
        self.assertEqual(w.step()['text'], 'Zaplanowane: „README” ruszy dziś 20:00.')
        self.assertIn('Zaplanowany start wątku: „README”, dziś 20:00, Sonnet 5.6.', talk.facts(w, NOON))
        self.assertTrue(w.cancel('polecenie-20270115-120000-2'))
        self.assertEqual((w.st['scheduled'], self.trail()), ([], ['proposed', 'yes', 'no']))
        w.answer(self.ask(w, order)['id'], 'yes')
        self.now += 8 * 3600
        self.assertIsNone(w.step())
        self.jobs.pop()()
        self.assertEqual((len(self.launched), self.trail()[-1]), (1, 'done'))

    def test_what_cannot_be_done_is_said_under_her_answer(self):
        q = self.ask(self.make(), {'kind': 'remind', 'text': 'x', 'at': '2027-01-15 08:00'})
        self.assertEqual((q['note'], q['choices']), ('Tego nie zrobię: ta pora już minęła (dziś 8:00).',
                                                     [['reply', 'Odpowiedz'], ['ok', 'OK']]))
        self.assertNotIn('plan', q)
        self.assertEqual(self.trail(), ['refused'])

    def test_what_the_cli_called_off_does_not_come_back_with_the_next_click(self):
        w = self.make()
        w.answer(self.ask(w)['id'], 'yes')
        w.answer(w.step()['id'], 'ok')
        q = self.ask(w, {'kind': 'task', 'text': 'x'})
        self.assertTrue(self.make().cancel(w.st['reminders'][0]['id']))  # another process, right before the click
        os.utime(w.path, (time.time() + 5, time.time() + 5))  # a coarse filesystem clock
        w.answer(q['id'], 'yes')
        self.assertEqual((w.st['reminders'], self.make().st['reminders']), ([], []))

    def test_a_start_that_cannot_be_marked_is_told_and_not_left_hanging(self):
        w = self.make()
        q, path = self.ask(w, {'kind': 'thread', 'text': 'README', 'repo': 'Luneta'}), w.path
        w.path = '/dev/null/x/wise-one.json'
        w.answer(q['id'], 'yes')
        self.assertEqual(w.current['text'], 'Nie odpaliłam „README”: nie mogę zapisać stanu.')
        w.path = path
        w.step()
        self.assertEqual((self.launched, self.jobs, w.st['scheduled'], self.trail()), ([], [], [], ['proposed', 'yes', 'failed']))

    def test_a_result_that_left_no_trace_is_said_to(self):
        w = self.make()
        w.answer(self.ask(w, {'kind': 'task', 'text': 'x'})['id'], 'yes')
        w.journal.file = '/dev/null/x'
        self.jobs.pop()()
        self.assertEqual(w.step()['text'], 'Dodane: #77 „x” (Inbox). Tego wyniku nie udało się zapisać w dzienniku.')

    def test_without_a_trace_or_a_place_to_keep_it_nothing_is_done(self):
        w = self.make()
        file = w.journal.file
        w.journal.file = '/dev/null/x'
        self.assertIn('nie mogę zapisać dziennika', self.ask(w)['note'])
        w.journal.file = file
        q = self.ask(w)
        w.journal.file = '/dev/null/x'
        w.answer(q['id'], 'yes')
        self.assertEqual((w.st['reminders'], w.step()['mood']), ([], 'worried'))
        w.journal.file = file
        q, path = self.ask(w), w.path
        w.path = '/dev/null/x/wise-one.json'
        w.answer(q['id'], 'yes')
        self.assertEqual((w.st['reminders'], w.current['text']), ([], 'Nie zapisałam przypomnienia: nie mogę zapisać stanu.'))
        w.path = path

    def test_what_she_can_do_and_the_names_she_is_given(self):
        w = self.make()
        self.assertEqual(w.can(), ['remind', 'task', 'thread'])
        self.assertEqual(w.choices(NOON), ['Projekty w Vikunji: Inbox, Luneta.', 'Repozytoria na tym komputerze: Luneta.'])
        w.vik = {'error': 'HTTP 502'}
        self.assertEqual(w.can(), ['remind', 'thread'])
        self.assertEqual(self.make(talk_actions=[]).can(), [])
        self.assertEqual(self.make(talk_actions=['task', 'rm']).can(), ['task'])
        self.assertEqual(self.make(skip_repos=['luneta']).can(), ['remind', 'task'])

    def test_reminders_are_among_what_she_knows(self):
        w = self.make()
        w.answer(self.ask(w)['id'], 'yes')
        self.assertEqual(talk.facts(w, NOON)[-2:], ['Przypomnienia, o które prosił:', '- dziś 13:00: „pranie”'])
        rid = w.st['reminders'][0]['id']
        self.assertTrue(w.cancel(rid))
        self.assertFalse(w.cancel(rid))

    def test_desktop_auto_action_runs_immediately_and_supports_undo(self):
        w = self.make(auto_actions=['remind'])
        q = self.ask(w, {'kind': 'remind', 'text': 'pranie', 'at': '+1h'})
        self.assertEqual(len(w.st['reminders']), 1)
        self.assertIn(['undo', 'Cofnij'], q['choices'])
        self.assertIn('Przypomnę na pulpicie dziś 13:00.', q['note'])
        w.answer(q['id'], 'undo')
        self.assertEqual(w.st['reminders'], [])
        self.assertIn('undone', self.trail())

    def test_what_she_does_at_once_is_not_done_under_the_lock(self):
        w = self.make(auto_actions=['task'])
        self.made_result = {'id': 7, 'link': 'https://v/tasks/7'}
        q = self.ask(w, {'kind': 'task', 'text': 'HUD'})
        self.assertEqual((self.made, q['text'], q['note']), ([], 'Proponuję.', 'Dodaję do Vikunji…'))  # a job of its own
        self.jobs.pop()()
        q = w.step()
        self.assertEqual((len(self.made), q['link'], [c[0] for c in q['choices']]),
                         (1, 'https://v/tasks/7', ['undo', 'open', 'reply', 'ok']))
        # "Cofnij" neither, and it can be tried again when it fails
        results, closed = [{'error': 'HTTP 502'}, {'ok': True}], []
        w.task_closer = lambda tid, done: (closed.append(tid), results.pop(0))[1]
        w.answer(q['id'], 'undo')
        self.assertEqual((closed, w.step()['text']), ([], 'Cofam…'))
        self.jobs.pop()()
        q = w.step()
        self.assertIn('HTTP 502', q['text'])
        self.assertEqual(q['choices'][0], ['undo', 'Jeszcze raz'])
        w.answer(q['id'], 'undo')
        self.jobs.pop()()
        self.assertEqual((closed, self.trail()), ([7, 7], ['auto', 'done', 'undo_failed', 'undone']))
        self.assertIn('zamknięto zadanie #7', w.step()['text'])

    def test_a_task_that_may_be_there_all_the_same_says_so_when_added_at_once(self):
        w = self.make(auto_actions=['task'])
        self.made_result = {'error': 'TimeoutError', 'unsure': True}
        self.ask(w, {'kind': 'task', 'text': 'HUD'})
        self.jobs.pop()()
        q = w.step()
        self.assertIn('mogło jednak powstać', q['note'])
        self.assertNotIn('undo', [c[0] for c in q['choices']])

    def test_after_a_look_at_the_web_a_note_waits_for_the_click(self):
        gen = SimpleNamespace(topic_names=lambda: ['luneta'], notes=[])
        gen.add_note = lambda topic, text: (gen.notes.append(text), {'ok': True})[1]
        for web in (False, True):
            w = self.make(auto_actions=['genesis_note', 'task'])
            w.genesis = gen
            w.talker = lambda text, now, web=web: {'text': 'Dopisuję.', 'mood': 'happy', 'web': web,
                                                   'action': {'kind': 'genesis_note', 'project': 'luneta', 'text': 'x'}}
            w.said('dopisz')
            self.jobs.pop()()
            self.assertEqual('yes' in [c[0] for c in w.step()['choices']], web)
            self.assertEqual(w.auto_kinds(web=web), ['task'] if web else ['genesis_note', 'task'])
        self.assertEqual(gen.notes, [])
        gen.add_note = lambda topic, text: {'error': 'TimeoutExpired', 'unsure': True}
        w.answer(w.owner_question()['id'], 'yes')
        self.jobs.pop()()
        self.assertIn('mogła jednak powstać', w.step()['text'])

    def test_a_task_being_added_when_the_dashboard_stopped_is_told_about(self):
        w = self.make()
        w.journal.add('auto', 'x-1', NOON, kind='task', text='HUD')
        self.assertEqual(w.journal.cut_short(), [('x-1', 'HUD')])

    def test_any_open_task_can_be_closed_by_its_number(self):
        w = self.make()
        w.feed(vik={'due': [{'id': 5, 'title': 'Termin'}], 'candidates': [], 'open': {9: 'Inne', 5: 'Termin'}, 'projects': PROJECTS})
        self.assertEqual(list(w._tasks()), [5, 9])  # what is listed to her first
        self.assertEqual(actions.check({'kind': 'task_close', 'task_id': 9}, NOON, ['task_close'], tasks=w._tasks())[0]['text'], 'Inne')

    def test_a_build_that_still_runs_is_not_run_again(self):
        b = {'repo': 'luneta', 'full_name': 'a/luneta', 'run_id': 3, 'status': 'running'}
        self.assertIn('jeszcze trwa', actions.check({'kind': 'build_rerun', 'repo': 'luneta'}, NOON, ['build_rerun'],
                                                    builds={'luneta': b})[1])
        self.assertIsNone(actions.check({'kind': 'build_rerun', 'repo': 'luneta'}, NOON, ['build_rerun'],
                                        builds={'luneta': dict(b, status='failure')})[1])


class TestPrompt(unittest.TestCase):
    def test_the_schema_and_the_rules_name_only_what_can_be_done(self):
        self.assertNotIn('action', talk.schema()['properties'])
        self.assertIn('tylko rozmawiasz', talk.system('Kim jestem.'))
        s = talk.schema(['remind'])
        self.assertEqual(s['properties']['action']['properties']['kind']['enum'], ['remind'])
        self.assertNotIn('action', s['required'])
        self.assertNotIn('action', talk.SCHEMA['properties'])
        text = talk.system('Kim jestem.', kinds=['remind'])
        self.assertIn('kind "remind"', text)
        self.assertNotIn('kind "task"', text)
        cmd = talk.command('claude', 'm', '/s', kinds=['remind'])
        self.assertEqual(json.loads(cmd[cmd.index('--json-schema') + 1]), s)

    def test_the_action_comes_out_of_the_answer_as_it_was(self):
        doc = {'structured_output': {'text': 'x', 'mood': 'happy', 'action': {'kind': 'remind'}}}
        self.assertEqual(talk.parse(json.dumps(doc))['action'], {'kind': 'remind'})
        doc['structured_output']['action'] = 'rm -rf'
        self.assertIsNone(talk.parse(json.dumps(doc))['action'])


if __name__ == '__main__':
    unittest.main()
