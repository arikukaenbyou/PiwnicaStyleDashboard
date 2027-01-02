import json
import os
import shutil
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from piwnica_dashboard import wise_one as wo

NOON = time.mktime((2027, 1, 15, 12, 0, 0, 0, 0, -1))  # a Friday, local time


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def t3_item(tid='th1', kind='question', run='r1'):
    return {'id': tid, 'kind': kind, 'title': 'Panel', 'project': 'Piwnica', 'path': '/r', 'link': f'https://t3/{tid}',
            'run': run, 'at': NOON - 60}


def cand(tid=943, updated='u1', path='/repos/piwnica'):
    return {'id': tid, 'title': 'Panel now', 'repo': 'piwnica', 'path': path, 'priority': 0, 'updated': updated, 'text': 'opis'}


class TestHelpers(unittest.TestCase):
    def test_slot_times(self):
        self.assertEqual(wo.slot_time('teraz', NOON), NOON)
        self.assertEqual(wo.slot_time('+2h', NOON), NOON + 7200)
        self.assertEqual(wo.slot_time('+30m', NOON), NOON + 1800)
        self.assertEqual(wo.slot_time('20:00', NOON), NOON + 8 * 3600)
        self.assertEqual(wo.slot_time('9:00', NOON), NOON + 21 * 3600)  # past today: tomorrow
        self.assertEqual(wo.slot_time('jutro 9:00', NOON), NOON + 21 * 3600)
        self.assertIsNone(wo.slot_time('25:00', NOON))
        self.assertIsNone(wo.slot_time('kiedyś', NOON))

    def test_when_in_words(self):
        self.assertEqual(wo.fmt_when(NOON + 9 * 3600, NOON), 'dziś 21:00')
        self.assertEqual(wo.fmt_when(NOON + 21 * 3600, NOON), 'jutro 9:00')
        self.assertEqual(wo.fmt_when(NOON - 18 * 3600, NOON), 'wczoraj 18:00')
        self.assertEqual(wo.fmt_when(NOON + 3 * 86400, NOON), 'pon 18.01 12:00')

    def test_quiet_hours_over_midnight(self):
        at = lambda h: time.mktime((2027, 1, 15, h, 30, 0, 0, 0, -1))  # noqa: E731
        self.assertTrue(wo.in_quiet(at(23), [23, 8]))
        self.assertTrue(wo.in_quiet(at(3), [23, 8]))
        self.assertFalse(wo.in_quiet(at(8), [23, 8]))
        self.assertTrue(wo.in_quiet(at(13), [13, 14]))
        self.assertFalse(wo.in_quiet(at(13), []))

    def test_limit_pct_counts_the_week_and_the_models_own_week(self):
        limits = [{'label': 'week', 'pct': 40.0, 'group': 'Claude'}, {'label': 'week opus', 'pct': 93.0, 'group': 'Claude'},
                  {'label': 'week sonnet', 'pct': 20.0}, {'label': 'week', 'pct': 99.0, 'group': 'Antigravity 228'}]
        self.assertEqual(wo.limit_pct(limits, 'opus'), 93.0)
        self.assertEqual(wo.limit_pct(limits, 'sonnet'), 40.0)
        self.assertIsNone(wo.limit_pct([], 'sonnet'))
        scoped = [{'label': 'week', 'pct': 40.0}, {'label': 'week sonnet-5-6', 'pct': 95.0}]  # as the claude panel names it
        self.assertEqual((wo.limit_pct(scoped, 'sonnet'), wo.limit_pct(scoped, 'opus')), (95.0, 40.0))

    def test_start_command_and_brief(self):
        spec = wo.DEFAULT_MODELS['opus']
        cmd = wo.start_command('/bin/t3', cand(), spec, 'origin/main')
        self.assertEqual(cmd[:5], ['/bin/t3', 'thread', 'start', '/repos/piwnica', '-'])
        for flag, value in (('--provider', 'claudeAgent'), ('--model', 'claude-opus-5-6'), ('--option', 'effort=high'),
                            ('--worktree', 'origin/main'), ('--branch', 'wise-one/943'), ('--title', '#943 Panel now')):
            self.assertEqual(cmd[cmd.index(flag) + 1], value)
        b = wo.brief(cand(), 'Opus 5.6', 'kontrakt')
        self.assertIn('#943', b)
        self.assertIn('Bez pusha', b)

    def test_thread_id_from_the_cli(self):
        self.assertEqual(wo.thread_id('{"threadId": "abc"}'), 'abc')
        self.assertEqual(wo.thread_id('{"thread": {"threadId": "abc"}}'), 'abc')
        self.assertEqual(wo.thread_id('started 28fc39a9-27b9-44b5-aac4-d8a78ade5cfe\n'), '28fc39a9-27b9-44b5-aac4-d8a78ade5cfe')
        self.assertIsNone(wo.thread_id('error'))

    def test_launch_refuses_without_t3_or_repo(self):
        self.assertIn('t3 not found', wo.launch(cand(), wo.DEFAULT_MODELS['sonnet'], '', t3='no-such-t3-here')['error'])
        self.assertIn('no repo', wo.launch(cand(path='/nonexistent'), wo.DEFAULT_MODELS['sonnet'], '', t3='/bin/true')['error'])

    def test_test_request_round_trip(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'sub', 'ask')
            self.assertIsNone(wo.take_test(p))
            wo.request_test('Hej', p)
            self.assertEqual(wo.take_test(p), 'Hej')
            self.assertFalse(os.path.exists(p))
        finally:
            shutil.rmtree(d)


class TestWiseOne(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-wise-')
        self.path = os.path.join(self.dir, 'state', 'wise-one.json')
        self.clock = Clock(NOON)
        self.launches, self.triaged = [], []
        self.verdict = {'ready': True, 'model': 'sonnet', 'reason': 'jasne UI', 'error': None}
        self.launch_result = {'thread': 'th-new'}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, front=lambda: None, talker=None, **sec):
        sec.setdefault('vikunja_url', 'https://v.example')
        return wo.WiseOne(sec, path=self.path, clock=self.clock, log=lambda s: None, spawn=lambda fn: fn(), front=front,
                          talker=talker,
                          triager=lambda c: (self.triaged.append(c['id']), self.verdict)[1],
                          launcher=lambda s, spec, why: (self.launches.append((s['id'], spec['model'])), self.launch_result)[1])

    def later(self, seconds):
        self.clock.t += seconds

    # -- the CI queue
    def ci(self, *waits, **more):
        """Panels with a job waiting for each of these minutes."""
        return {'builds': dict({'error': None, 'age': 3.0, 'queue': [
            dict({'id': i, 'repo': 'gra', 'job': 'test', 'ref': 'main', 'status': 'waiting', 'since': self.clock.t - m * 60,
                  'runs_on': ['deploy'], 'stuck': False, 'link': 'https://git.example/r/1'}, **more)
            for i, m in enumerate(sorted(waits, reverse=True))]})}

    def test_a_jam_in_the_ci_queue_is_told_once(self):
        w = self.make()
        w.feed(panels=self.ci(19, 3))
        self.assertIsNone(w.step())
        w.feed(panels=self.ci(21, 5))
        q = w.step()
        self.assertEqual((q['kind'], q['head']), ('queue', 'Zator w Forgejo'))
        self.assertIn('czekają 2 zadania. Najdłużej gra „test” (main): 21 min.', q['text'])
        self.assertEqual(w.answer(q['id'], 'open'), [('open', 'https://git.example/r/1')])
        self.later(600)
        w.feed(panels=self.ci(15))  # the first one went, the next is not far from the limit: the same jam
        self.assertIsNone(w.step())
        w.feed(panels=self.ci(25))
        self.assertIsNone(w.step())
        w = self.make()  # also after a restart
        w.feed(panels=self.ci(25))
        self.assertIsNone(w.step())
        w.feed(panels=self.ci(2))  # over
        w.step()
        self.later(3600)
        w.feed(panels=self.ci(30))
        self.assertEqual(w.step()['kind'], 'queue')

    def test_the_jam_question_goes_when_the_queue_moves(self):
        w = self.make()
        w.feed(panels=self.ci(40))
        self.assertEqual(w.step()['kind'], 'queue')
        w.feed(panels={'builds': {'error': 'OSError', 'queue': [], 'age': 3.0}})  # Forgejo away: nothing is known
        self.assertEqual(w.step()['kind'], 'queue')
        w.feed(panels=self.ci())
        self.assertIsNone(w.step())

    def test_old_or_unreadable_queue_raises_nothing(self):
        for more in ({'age': 900.0}, {'error': 'OSError'}, {'queue': None}):
            w = self.make()
            p = self.ci(60)
            p['builds'].update(more)
            w.feed(panels=p)
            self.assertIsNone(w.step(), more)
        w = self.make(queue_wait_min=0)
        w.feed(panels=self.ci(60, stuck=True))
        self.assertIsNone(w.step())

    def test_no_runner_for_a_job_is_told_before_the_limit(self):
        w = self.make()
        w.feed(panels=self.ci(2, stuck=True))  # a runner may be restarting
        self.assertIsNone(w.step())
        w.feed(panels=self.ci(6, stuck=True))
        q = w.step()
        self.assertEqual(q['head'], 'Brak runnera')
        self.assertIn('runner „deploy”', q['text'])
        w.answer(q['id'], 'later')
        self.later(3601)
        w.feed(panels=self.ci(7, stuck=True))
        self.assertEqual(w.step()['head'], 'Brak runnera')

    def test_t3_question_open_and_it_stays_answered_for_that_run(self):
        w = self.make()
        w.feed(t3={'items': [t3_item()]})
        q = w.step()
        self.assertEqual((q['kind'], q['head']), ('t3', 'Decyzja w T3'))
        self.assertIn('Piwnica', q['text'])
        self.assertIs(w.step(), q)  # the same question while it stands
        self.assertEqual(w.answer(q['id'], 'open'), [('open', 'https://t3/th1')])
        self.later(3600)
        self.assertIsNone(w.step())
        w.feed(t3={'items': [t3_item(run='r2')]})  # a new run waits again
        self.assertEqual(w.step()['sig'], 'r2')

    def test_later_snoozes_an_hour_and_the_pause_between_questions(self):
        w = self.make(ask_every=90)
        w.feed(t3={'items': [t3_item()]})
        q = w.step()
        w.answer(q['id'], 'later')
        self.assertIsNone(w.step())
        self.later(100)
        self.assertIsNone(w.step())  # still snoozed
        self.later(3600)
        self.assertIsNotNone(w.step())

    def test_a_question_goes_away_when_its_thread_no_longer_waits(self):
        w = self.make()
        w.feed(t3={'items': [t3_item()]})
        self.assertIsNotNone(w.step())
        w.feed(t3={'items': []})
        self.assertIsNone(w.step())

    def test_unanswered_question_steps_aside_for_an_hour(self):
        w = self.make(ask_timeout_min=10)
        w.feed(t3={'items': [t3_item('a'), t3_item('b')]})
        self.assertEqual(w.step()['key'], 't3:a')
        self.later(11 * 60)
        self.assertEqual(w.step()['key'], 't3:b')

    def test_proposal_goes_away_when_the_task_is_taken(self):
        w = self.make()
        w.feed(vik={'due': [], 'candidates': [cand()]})
        w.step()
        self.assertEqual(w.step()['kind'], 'task')
        w.feed(vik={'due': [], 'candidates': [cand()], 'error': 'HTTP 502'})
        self.assertIsNotNone(w.step())  # a failed poll keeps it
        w.feed(vik={'due': [], 'candidates': [], 'error': None})
        self.assertIsNone(w.step())

    def test_back_from_a_game_the_question_gets_its_time_again(self):
        w = self.make(ask_timeout_min=10)
        w.feed(t3={'items': [t3_item('a'), t3_item('b')]})
        self.assertEqual(w.step()['key'], 't3:a')
        self.later(3600)  # a game, no steps
        w.resume()
        self.assertEqual(w.step()['key'], 't3:a')

    def test_the_project_in_hand_goes_first_and_she_says_so(self):
        other = dict(t3_item('other'), project='Luneta', path='/luneta', at=NOON)
        urgent = dict(t3_item('urgent', kind='question'), project='Luneta', path='/luneta')
        mine = t3_item('mine', kind='finished')
        t3 = {'items': [dict(other, kind='finished'), mine], 'here': {'project': 'Piwnica', 'path': '/r'}, 'working': 2}
        w = self.make()
        w.feed(t3=t3)
        q = w.step()
        self.assertEqual(q['key'], 't3:mine')
        self.assertTrue(q['text'].startswith('Jesteś przy „Piwnica”, więc to najpierw. „Panel”'), q['text'])
        w = self.make()
        w.feed(t3=dict(t3, items=[urgent, mine]))
        self.assertEqual(w.step()['key'], 't3:urgent')  # a decision still goes before a finished thread
        w = self.make(context=False)
        w.feed(t3=t3)
        q = w.step()
        self.assertEqual((q['key'], q['text']), ('t3:other', '„Panel” (Luneta) skończył pracę. Zerkniesz?'))

    def test_proposals_the_repo_in_hand_first_within_a_priority(self):
        w = self.make()
        here = {'items': [], 'here': {'project': 'x', 'path': '/repos/b'}, 'working': 3}
        w.feed(t3=here, vik={'due': [], 'candidates': [dict(cand(1, path='/repos/a'), priority=3), cand(2, path='/repos/a'),
                                                       cand(3, path='/repos/b')]})
        w.step()
        q = w.step()
        self.assertEqual(q['key'], 'task:1')  # the owner's priority wins
        self.assertTrue(q['text'].startswith('W T3 już pracują 3 wątki. #1'), q['text'])
        w.answer(q['id'], 'skip')
        self.later(4 * 3600)
        w.step()
        self.assertEqual(w.step()['key'], 'task:3')

    def test_the_program_in_front_is_asked_for_once_per_question(self):
        asked = []
        w = self.make(front=lambda: asked.append(1) or 'VS Code')
        w.step()
        self.assertEqual(asked, [])  # nothing to ask about: no xprop
        w.feed(t3={'items': [t3_item()]})
        self.assertTrue(w.step()['text'].startswith('Przerywam na chwilę (VS Code). W „Piwnica”'))
        w.step()
        self.assertEqual(asked, [1])
        w = self.make(front=lambda: asked.append(1))
        w.feed(t3={'items': [t3_item()]}, game=True)
        self.assertTrue(w.step()['text'].startswith('Grasz, więc krótko. '))
        self.assertEqual(asked, [1])

    def test_quiet_hours(self):
        w = self.make(quiet_hours=[11, 13])
        w.feed(t3={'items': [t3_item()]})
        self.assertIsNone(w.step())

    def test_due_question_and_remind_tomorrow(self):
        w = self.make()
        w.feed(vik={'due': [{'id': 5, 'title': 'Podatki', 'due': NOON - 3600, 'overdue': True}], 'candidates': []})
        q = w.step()
        self.assertEqual(q['head'], 'Termin minął')
        self.assertIn('dziś 11:00', q['text'])
        self.assertEqual([c[0] for c in q['choices']], ['open', 'tomorrow', 'skip'])  # no repo: no agent
        self.assertEqual(q['link'], 'https://v.example/tasks/5')
        w.answer(q['id'], 'tomorrow')
        self.later(12 * 3600)
        self.assertIsNone(w.step())
        self.later(10 * 3600)  # 9:00 tomorrow has passed
        self.assertEqual(w.step()['key'], 'due:5')

    def test_proposal_triages_first_then_asks_when_and_starts_at_that_time(self):
        w = self.make(slots=['teraz', '20:00'])
        w.feed(vik={'due': [], 'candidates': [cand()]})
        q = w.step()
        self.assertEqual(self.triaged, [943])
        self.assertIsNone(q)  # the verdict came in during this step; asked on the next one
        q = w.step()
        self.assertEqual(q['kind'], 'task')
        self.assertIn('proponuję Sonnet 5.6. jasne UI', q['text'])
        self.assertEqual([c[1] for c in q['choices']], ['Teraz', 'dziś 20:00', 'Opus 5.6 zamiast', 'Nie teraz'])
        at20 = q['choices'][1][0]
        w.answer(q['id'], at20)
        self.assertEqual(w.st['scheduled'][0]['model'], 'sonnet')
        self.later(7 * 3600)
        w.step()
        self.assertEqual(self.launches, [])
        self.later(3600 + 5)
        w.step()
        self.assertEqual(self.launches, [(943, 'claude-sonnet-5-6')])
        self.assertEqual(w.st['scheduled'], [])
        self.later(100)
        note = w.step()
        self.assertEqual(note['head'], 'Ruszyło')
        self.assertIn('Sonnet 5.6', note['text'])
        w.answer(note['id'], 'ok')
        self.later(100)
        self.assertIsNone(w.step())

    def test_the_other_model_then_now(self):
        w = self.make()
        w.feed(vik={'due': [], 'candidates': [cand()]})
        w.step()
        q = w.step()
        w.answer(q['id'], 'model:opus')
        q2 = w.step()  # the follow-up shows at once
        self.assertEqual(q2['model'], 'opus')
        self.assertIn('Opus 5.6', q2['text'])
        w.answer(q2['id'], q2['choices'][0][0])  # Teraz
        w.step()
        self.assertEqual(self.launches, [(943, 'claude-opus-5-6')])

    def test_not_ready_task_is_never_proposed(self):
        self.verdict = {'ready': False, 'model': 'sonnet', 'reason': 'czeka na grafiki', 'error': None}
        w = self.make()
        w.feed(vik={'due': [], 'candidates': [cand(1), cand(2)]})
        w.step()
        w.step()  # 1 judged not ready and hushed; 2 goes to triage
        self.assertEqual(self.triaged, [1, 2])
        self.assertIsNone(w.step())

    def test_triage_daily_cap_and_reuse_until_the_task_changes(self):
        w = self.make(triage_daily=1)
        w.feed(vik={'due': [], 'candidates': [cand()]})
        w.step()
        w.step()
        self.assertEqual(self.triaged, [943])
        w.feed(vik={'due': [], 'candidates': [cand(updated='u2')]})
        w.current = None
        w.step()
        self.assertEqual(self.triaged, [943])  # cap reached today

    def test_proposals_are_spaced_out(self):
        w = self.make(propose_every_h=3)
        w.feed(vik={'due': [], 'candidates': [cand(1), cand(2)]})
        w.step()
        q = w.step()
        w.answer(q['id'], 'skip')
        self.later(3600)
        w.step()
        self.assertIsNone(w.step())
        self.later(3 * 3600)
        w.step()
        self.assertEqual(w.step()['key'], 'task:2')

    def test_limit_gate_asks_before_starting(self):
        w = self.make(limit_gate=90)
        w.feed(vik={'due': [], 'candidates': [cand()]}, limits=[{'label': 'week opus', 'pct': 95.0}])
        w.step()
        q = w.step()
        w.answer(q['id'], 'model:opus')
        q = w.step()
        w.answer(q['id'], q['choices'][0][0])
        self.later(100)
        q = w.step()
        self.assertEqual(self.launches, [])
        self.assertEqual(q['head'], 'Limit prawie zużyty')
        self.assertIn('95%', q['text'])
        w.answer(q['id'], 'sonnet')
        w.step()
        self.assertEqual(self.launches, [(943, 'claude-sonnet-5-6')])

    def test_late_start_asks_and_cancel(self):
        w = self.make(late_minutes=20)
        w._schedule(cand(), 'sonnet', '', NOON - 3600, NOON - 7200)
        q = w.step()
        self.assertEqual(q['head'], 'Spóźniony start')
        self.assertEqual(self.launches, [])
        w.answer(q['id'], 'cancel')
        self.assertEqual(w.st['scheduled'], [])

    def test_failed_start_is_reported(self):
        self.launch_result = {'error': 't3 exit 1: no server'}
        w = self.make()
        w._schedule(cand(), 'sonnet', '', NOON, NOON)
        w.step()
        self.later(100)
        q = w.step()
        self.assertEqual(q['head'], 'Nie ruszyło')
        self.assertIn('no server', q['text'])
        self.assertIn('no server', w.status()['error'])

    def test_state_survives_a_restart_and_an_interrupted_start_asks(self):
        w = self.make()
        w._schedule(cand(), 'sonnet', 'x', NOON + 600, NOON)
        w.st['scheduled'][0]['starting'] = True
        w.save()
        w2 = self.make()
        s = w2.st['scheduled'][0]
        self.assertTrue(s['ask'])
        self.later(700)
        q = w2.step()
        self.assertEqual(q['head'], 'Start przerwany')
        self.assertEqual(self.launches, [])
        w2.answer(q['id'], 'go')
        w2.step()
        self.assertEqual(self.launches, [(943, 'claude-sonnet-5-6')])

    def test_cli_cancel_reaches_the_running_instance(self):
        w = self.make()
        w._schedule(cand(), 'sonnet', '', NOON + 3600, NOON)
        w.save()
        time.sleep(0.01)
        self.assertTrue(self.make().cancel(943))
        os.utime(self.path, (time.time() + 5, time.time() + 5))  # a coarse filesystem clock
        w.step()
        self.assertEqual(w.st['scheduled'], [])

    def test_a_start_under_way_is_not_offered_again_when_the_cli_saves(self):
        w = self.make()
        jobs = []
        w.spawn = jobs.append  # `t3 thread start` takes its time
        w._schedule(cand(), 'sonnet', '', NOON, NOON)
        w._schedule(cand(7), 'sonnet', '', NOON + 3600, NOON)
        self.assertIsNone(w.step())
        self.assertTrue(self.make().cancel(7))
        os.utime(self.path, (time.time() + 5, time.time() + 5))
        self.assertIsNone(w.step())  # no 'Start przerwany' for the one being started
        self.assertEqual(len(jobs), 1)
        jobs[0]()
        self.assertEqual((w.st['scheduled'], self.launches), ([], [(943, 'claude-sonnet-5-6')]))

    def test_a_file_that_appeared_later_is_read(self):
        cli = self.make()  # `wise-one --triage` started before the dashboard ever saved
        w = self.make()
        w._schedule(cand(), 'sonnet', '', NOON + 3600, NOON)
        w.save()
        cli.reload_if_changed()
        self.assertEqual([s['id'] for s in cli.st['scheduled']], [943])

    def test_a_full_disk_is_an_error_not_an_exception_and_starts_nothing(self):
        w = self.make()
        w._schedule(cand(), 'sonnet', '', NOON, NOON)
        w.path = '/dev/null/x/wise-one.json'
        w.step()
        self.assertEqual(self.launches, [])
        self.assertIn('state: ', w.status()['error'])
        w.path = self.path  # room again: it starts
        w.step()
        self.assertEqual(len(self.launches), 1)

    def test_a_launcher_that_raises_is_reported(self):
        w = self.make()

        def broken(*_a):
            raise UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte')
        w.launcher = broken
        w._schedule(cand(), 'sonnet', '', NOON, NOON)
        w.step()
        self.assertEqual((w.st['scheduled'], w.st['notes'][0]['head']), ([], 'Nie ruszyło'))

    def test_test_question(self):
        w = self.make()
        w.test('Hej')
        q = w.step()
        self.assertEqual((q['kind'], q['text']), ('test', 'Hej'))
        self.assertEqual(w.answer(q['id'], 'ok'), [])
        self.assertEqual(w.answer('stale-id', 'ok'), [])

    def test_test_question_alone_shows_during_a_game(self):
        w = self.make()
        w.feed(t3={'items': [t3_item()]})
        self.assertIsNone(w.owner_question(NOON))  # a real question is not the owner's own
        w.step(NOON)
        self.assertIsNone(w.owner_question(NOON))  # nor is it once it is on screen
        w.test('Hej', NOON)
        self.assertEqual(w.owner_question(NOON + 60)['text'], 'Hej')
        self.assertIsNone(w.owner_question(NOON + 11 * 60))  # unanswered: gone after ask_timeout_min

    # -- talking: what the owner writes to her and what she answers (talk.py is the talker) ----------
    def talking(self, answer=None, **sec):
        """A WiseOne whose answers come when the test lets them: self.jobs holds the calls under way."""
        self.heard, self.jobs = [], []
        answer = answer or (lambda text, now: {'text': f'Słyszę: {text}', 'mood': 'amused', 'error': None})
        w = self.make(talker=lambda text, now: (self.heard.append((text, now)), answer(text, now))[1], **sec)
        w.spawn = self.jobs.append
        return w

    def test_what_the_owner_says_stands_in_the_bubble_until_her_answer_replaces_it(self):
        w = self.talking()
        changed = []
        w.on_change = lambda: changed.append(1)
        self.assertTrue(w.said('  co   tam? '))
        q = w.step()
        self.assertEqual((q['kind'], q['head'], q['text'], q['choices'], q['wait']), ('talk', 'Ty: co tam?', '…', [], True))
        self.assertNotIn('mood', q)
        self.later(100)
        self.assertIs(w.step(), q)  # thinking takes as long as it takes
        self.assertEqual(changed, [])
        self.jobs.pop()()
        a = w.step()
        self.assertEqual((a['kind'], a['head'], a['text'], a['mood']), ('talk', 'Ty: co tam?', 'Słyszę: co tam?', 'amused'))
        self.assertEqual(a['choices'], [['reply', 'Odpowiedz'], ['ok', 'OK']])
        self.assertNotIn('wait', a)
        self.assertNotEqual(a['id'], q['id'])  # a new bubble for the page
        self.assertEqual((changed, self.heard), ([1], [('co tam?', NOON)]))
        self.assertEqual(w.answer(a['id'], 'ok'), [])
        self.assertIsNone(w.step())

    def test_what_her_answer_changed_in_her_memory_stands_under_it(self):
        w = self.talking(lambda text, now: {'text': 'Mam.', 'mood': 'happy', 'error': None,
                                            'note': 'Zapisane w pamięci: Lubi konkret.\nUsunięte z pamięci: Pije kawę.'})
        w.said('zapamiętaj, że lubię konkret')
        self.jobs.pop()()
        q = w.step()
        self.assertEqual((q['text'], q['note']), ('Mam.', 'Zapisane w pamięci: Lubi konkret.\nUsunięte z pamięci: Pije kawę.'))
        w = self.talking(lambda text, now: {'text': 'Hej.', 'mood': 'happy', 'error': None, 'note': None})
        w.said('hej')
        self.jobs.pop()()
        q = w.step()
        self.assertEqual((q['text'], 'note' in q), ('Hej.', False))

    def test_reply_keeps_her_answer_in_sight_and_asks_for_the_box(self):
        w = self.talking()
        w.said('hej')
        self.jobs.pop()()
        a = w.step()
        self.later(170)
        self.assertEqual(w.answer(a['id'], 'reply'), [('talk', None)])
        self.later(170)  # the three minutes count again from the click
        self.assertIs(w.step(), a)
        w.said('i co dalej?')
        self.assertEqual(w.step()['head'], 'Ty: i co dalej?')

    def test_her_answer_steps_aside_by_itself_and_is_not_asked_again(self):
        w = self.talking(talk_show_min=2)
        w.said('hej')
        self.jobs.pop()()
        self.later(119)
        self.assertEqual(w.step()['kind'], 'talk')
        self.later(2)
        self.assertIsNone(w.step())
        self.assertEqual(w.st['quiet'], {})
        self.later(7200)
        self.assertIsNone(w.step())

    def test_talking_is_the_owners_doing_the_quiet_hours_do_not_stop_it(self):
        w = self.talking(quiet_hours=[0, 24])
        w.feed(t3={'items': [t3_item()]})
        self.assertIsNone(w.step())  # the quiet hours
        w.said('śpisz?')
        self.assertEqual(w.step()['kind'], 'talk')
        self.jobs.pop()()
        w.answer(w.step()['id'], 'ok')
        self.assertIsNone(w.step())

    def test_talking_goes_in_front_of_a_question_which_comes_back_after_it(self):
        w = self.talking(ask_every=90)
        w.feed(t3={'items': [t3_item()]})
        q = w.step()
        self.assertEqual(q['kind'], 't3')
        w.said('chwila')
        self.assertEqual(w.step()['kind'], 'talk')  # in front of the question
        self.jobs.pop()()
        w.answer(w.step()['id'], 'ok')
        self.assertIsNone(w.step())  # the pause between two bubbles
        self.later(91)
        self.assertEqual(w.step()['key'], q['key'])  # the question was not answered: it is back

    def test_a_sentence_said_meanwhile_waits_and_only_the_last_answer_shows(self):
        w = self.talking()
        w.said('po pierwsze')
        w.said('po drugie')
        self.assertEqual((w.step()['head'], len(self.jobs)), ('Ty: po pierwsze', 1))
        self.jobs.pop(0)()
        q = w.step()
        self.assertEqual((q['head'], q['text'], len(self.jobs)), ('Ty: po drugie', '…', 1))
        self.jobs.pop(0)()
        self.assertEqual(w.step()['text'], 'Słyszę: po drugie')
        self.assertEqual([t for t, _now in self.heard], ['po pierwsze', 'po drugie'])
        for i in range(9):  # a runaway script: the newest five wait, no more
            w.said(f'zdanie {i}')
        self.assertEqual(w.heard, [f'zdanie {i}' for i in range(4, 9)])

    def test_no_answer_says_why_in_the_bubble(self):
        w = self.talking(lambda text, now: {'text': None, 'error': 'brak odpowiedzi w 90 s'})
        w.said('hej')
        self.jobs.pop()()
        a = w.step()
        self.assertEqual((a['text'], a['mood']), ('Nie mogę teraz odpowiedzieć: brak odpowiedzi w 90 s.', 'worried'))
        self.assertEqual(a['choices'], [['reply', 'Jeszcze raz'], ['ok', 'OK']])

        def broken(text, now):
            raise RuntimeError('boom')
        w = self.talking(broken)
        w.said('hej')
        self.jobs.pop()()
        self.assertEqual(w.step()['text'], 'Nie mogę teraz odpowiedzieć: RuntimeError: boom.')

    def test_a_call_that_never_returns_is_given_up_and_its_late_answer_dropped(self):
        w = self.talking(talk_timeout=90)
        w.said('hej')
        self.later(150)
        self.assertEqual(w.step()['wait'], True)
        self.later(1)
        self.assertIsNone(w.step())
        self.assertIsNone(w.talking)
        self.jobs.pop()()  # it returns after all
        self.assertIsNone(w.step())
        w.said('jeszcze raz')  # and she can be talked to again
        self.jobs.pop()()
        self.assertEqual(w.step()['text'], 'Słyszę: jeszcze raz')

    def test_a_conversation_shows_during_a_game_and_a_long_sentence_is_cut_in_the_head(self):
        w = self.talking()
        w.said('a' * 400, NOON)
        q = w.owner_question(NOON + 1)
        self.assertEqual((q['wait'], len(q['head']), q['head'][-1]), (True, len('Ty: ') + 160, '…'))
        self.jobs.pop()()
        self.assertEqual(w.owner_question(NOON + 2)['text'], 'Słyszę: ' + 'a' * 400)
        self.assertIsNone(w.owner_question(NOON + 600))  # the answer stood its three minutes

    def test_without_a_talker_or_without_words_nothing_is_said(self):
        self.assertFalse(self.make().said('hej'))
        w = self.talking()
        self.assertFalse(w.said('   '))
        self.assertEqual((self.jobs, w.step()), ([], None))

    def test_state_file_is_json_and_pruned(self):
        w = self.make()
        w.hush('t3:old', 'r', NOON - 1)
        w.feed(t3={'items': [t3_item()]})
        q = w.step()
        w.answer(q['id'], 'skip')
        with open(self.path) as f:
            doc = json.load(f)
        self.assertEqual(sorted(doc['quiet']), ['t3:th1'])
        self.assertEqual(w.status(), {'asking': None, 'scheduled': 0, 'error': None})


class TestSendThread(unittest.TestCase):
    def test_an_id_with_a_percent_sign_goes_through_and_an_option_does_not(self):
        calls = []

        def run(cmd, **kw):
            calls.append((cmd[1:], kw['input']))
            return SimpleNamespace(returncode=0, stdout='{}', stderr='')

        with mock.patch.object(wo.triage_mod, 'program', lambda t3: '/usr/bin/t3'):
            self.assertEqual(wo.send_thread('thread%3A42', 'Dalej', run=run), {'ok': True, 'thread': 'thread%3A42'})
            for bad in ('--help', '', 'a b', None):
                self.assertIn('error', wo.send_thread(bad, 'Dalej', run=run))
        self.assertEqual(calls, [(['thread', 'send', 'thread%3A42', '-', '--json'], 'Dalej')])


if __name__ == '__main__':
    unittest.main()
