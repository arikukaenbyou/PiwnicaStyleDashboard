"""Daily rhythm (rhythm.py) and short spoken calibration for Wise One's questions."""
import os
import shutil
import tempfile
import unittest
from datetime import datetime

from piwnica_dashboard import config, rhythm, wise_one
from piwnica_dashboard.collect import afterlife, builds, updates


def at(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute).timestamp()


def iso_at(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute).astimezone().isoformat()


class TestRhythmModule(unittest.TestCase):
    def test_in_window_and_due_part_boundaries(self):
        sec = {'rhythm': True, 'rhythm_morning': [8, 12], 'rhythm_evening': [20, 23]}
        self.assertIsNone(rhythm.due_part(at(2027, 1, 15, 7, 59), sec, {}))
        self.assertEqual(rhythm.due_part(at(2027, 1, 15, 8, 0), sec, {}), ('morning', '2027-01-15'))
        self.assertIsNone(rhythm.due_part(at(2027, 1, 15, 12, 0), sec, {}))
        self.assertEqual(rhythm.due_part(at(2027, 1, 15, 20, 15), sec, {}), ('evening', '2027-01-15'))
        self.assertIsNone(rhythm.due_part(at(2027, 1, 15, 23, 0), sec, {}))
        self.assertIsNone(rhythm.due_part(at(2027, 1, 15, 9, 0), sec, {'morning': '2027-01-15'}))
        self.assertEqual(rhythm.due_part(at(2027, 1, 16, 9, 0), sec, {'morning': '2027-01-15'}), ('morning', '2027-01-16'))
        self.assertIsNone(rhythm.due_part(at(2027, 1, 15, 9, 0), {'rhythm': False}, {}))
        self.assertIsNone(rhythm.due_part(at(2027, 1, 15, 9, 0), {}, {}))
        self.assertTrue(config.DEFAULTS['wise_one']['rhythm'])

    def test_morning_combines_all_four_sources_and_keeps_spoken_form_clean(self):
        now = at(2027, 1, 15, 9, 0)
        doc = rhythm.build(
            'morning', now,
            t3={'working': 1, 'items': [
                {'id': '1', 'kind': 'question', 'project': 'afterlife', 'title': 'Długi tytuł wątku'},
                {'id': '2', 'kind': 'plan', 'project': 'Piwnica', 'title': 'Plan B'},
            ]},
            vik={'due': [
                {'id': 42, 'title': 'Rachunki', 'due': at(2027, 1, 14, 12, 0), 'overdue': True},
                {'id': 43, 'title': 'Dentysta', 'due': at(2027, 1, 15, 16, 0), 'overdue': False},
            ]},
            panels={
                'now': {'fixedSoon': [{'title': 'Spotkanie', 'startAt': iso_at(2027, 1, 15, 11, 0)}]},
                'updates': {'items': [{'id': 'pve', 'name': 'Proxmox', 'status': 'critical'}]},
                'builds': {'items': [{'repo': 'afterlife', 'status': 'failure'}]},
            },
            reminders=[{'id': 'r1', 'text': 'Zadzwonić', 'at': at(2027, 1, 15, 14, 30)}],
        )
        self.assertEqual(doc['head'], 'Plan na dziś')
        self.assertEqual(doc['mood'], 'worried')
        self.assertIn('Kalendarz: 11:00 Spotkanie.', doc['text'])
        self.assertIn('Vikunja:', doc['text'])
        self.assertIn('#42', doc['text'])
        self.assertIn('Przypomnienia: 1', doc['text'])
        self.assertIn('T3: 2 wątki czekają (afterlife, Piwnica).', doc['text'])
        self.assertIn('Homelab:', doc['text'])
        self.assertIn('Dzień dobry! Plan na dziś.', doc['say'])
        self.assertNotIn('#42', doc['say'])
        self.assertNotIn('Długi tytuł wątku', doc['say'])
        self.assertIn('afterlife, Piwnica', doc['say'])

    def test_an_evening_that_goes_past_midnight_is_one_evening(self):
        sec = {'rhythm': True, 'rhythm_evening': [21, 2]}
        done = {'morning': '2027-01-16', 'evening': '2027-01-15'}
        self.assertEqual(rhythm.due_part(at(2027, 1, 16, 0, 5), sec, {}), ('evening', '2027-01-15'))
        self.assertIsNone(rhythm.due_part(at(2027, 1, 16, 0, 5), sec, done))
        self.assertEqual(rhythm.due_part(at(2027, 1, 16, 21, 30), sec, done), ('evening', '2027-01-16'))

    def test_a_source_that_is_down_is_not_all_clear(self):
        for part, clear in (('morning', 'czysto'), ('evening', 'domknięte')):
            doc = rhythm.build(part, at(2027, 1, 15, 9, 0), t3={'items': []}, vik={'due': [], 'error': 'HTTP 502'})
            self.assertNotIn(clear, doc['text'] + doc['say'])
            self.assertIn('Vikunja: brak świeżych danych', doc['text'])
            doc = rhythm.build(part, at(2027, 1, 15, 9, 0), t3={'items': []}, vik={'due': []}, panels={
                'builds': {'items': [], 'error': 'HTTP 502'}, 'now': {'error': 'timed out'}, 'updates': {'error': 'no token'}})
            self.assertNotIn(clear, doc['text'] + doc['say'])
            self.assertIn('kalendarz, buildy: brak świeżych danych', doc['text'])  # no token: not set up, nothing is missing

    def test_an_old_alert_does_not_pass_for_a_fresh_look(self):
        text = rhythm.build('morning', at(2027, 1, 15, 9, 0), t3={'items': []}, vik={'due': []}, panels={
            'updates': {'error': 'HTTP 502', 'items': [{'name': 'router', 'status': 'attention'}]}})['text']
        self.assertIn('router', text)
        self.assertIn('aktualizacje: brak świeżych danych', text)

    def test_a_server_that_went_away_in_the_night_is_not_all_clear(self):
        now, up = [at(2027, 1, 14, 20, 0)], [True]
        doc = {'generatedAt': iso_at(2027, 1, 14, 20), 'items': [], 'now': [],
               'fixedSoon': [{'title': 'Dentysta', 'startAt': iso_at(2027, 1, 15, 10)}]}

        def fetch(url, *args, **kw):
            if not up[0]:
                raise OSError('HTTP 502')
            return doc
        with tempfile.NamedTemporaryFile('w', suffix='.token') as tok:  # the real collectors: they keep what they had
            tok.write('lnt_' + 'x' * 43)
            tok.flush()
            kw = {'background': False, 'fetch': fetch, 'clock': lambda: now[0]}
            after = afterlife.AfterlifeCollector('https://x.example', tok.name, **kw)
            upd = updates.UpdatesCollector('https://x.example', tok.name, **kw)
            bld = builds.BuildsCollector('https://git.example', tok.name, **kw)

            def panels():
                return {'now': after.sample()[1], 'updates': upd.sample(), 'builds': bld.sample()}
            panels()
            up[0], now[0] = False, at(2027, 1, 15, 9, 0)
            text = rhythm.build('morning', now[0], t3={'items': []}, vik={'due': []}, panels=panels())['text']
        self.assertNotIn('czysto', text)
        self.assertIn('kalendarz, buildy, aktualizacje: brak świeżych danych', text)

    def test_the_verb_goes_with_the_number_of_threads(self):
        for n, day, evening in ((1, 'działa 1 wątek', 'pracuje jeszcze 1 wątek'), (2, 'działają 2 wątki', 'pracują jeszcze 2 wątki'),
                                (5, 'działa 5 wątków', 'pracuje jeszcze 5 wątków'), (22, 'działają 22 wątki', 'pracują jeszcze 22 wątki')):
            t3 = {'items': [], 'working': n}
            self.assertIn(day, rhythm.build('morning', at(2027, 1, 15, 9, 0), t3=t3)['text'])
            doc = rhythm.build('evening', at(2027, 1, 15, 21, 0), t3=t3)
            self.assertIn(day, doc['text'])
            self.assertIn(evening, doc['say'])

    def test_morning_empty_day(self):
        doc = rhythm.build('morning', at(2027, 1, 15, 9, 0), t3={'working': 0, 'items': []}, vik={'due': []})
        self.assertEqual(doc['mood'], 'happy')
        self.assertIn('czysto', doc['text'])

    def test_evening_counts_launched_today_and_asks_for_wrap_up(self):
        now = at(2027, 1, 15, 21, 0)
        doc = rhythm.build(
            'evening', now,
            t3={'working': 0, 'items': [{'id': '1', 'kind': 'question', 'project': 'afterlife', 'title': 'x'}]},
            vik={'due': [{'id': 9, 'title': 'Wysłać', 'due': at(2027, 1, 15, 18, 0), 'overdue': False}]},
            launched=[
                {'task': 1, 'at': at(2027, 1, 15, 10, 0)},
                {'task': 2, 'at': at(2027, 1, 15, 15, 0)},
                {'task': 3, 'at': at(2027, 1, 14, 15, 0)},  # yesterday: not counted
            ],
        )
        self.assertEqual(doc['head'], 'Domknięcie dnia')
        self.assertIn('Dziś ruszyły 2 wątki w T3.', doc['text'])
        self.assertIn('Wisi jeszcze:', doc['text'])
        self.assertTrue(doc['text'].endswith('Co dziś domykamy, a co przerzucamy na jutro?'))
        self.assertIn('Wieczorne domknięcie.', doc['say'])


class TestWiseOneRhythmAndVoiceCalibration(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-rhythm-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, 'wise-one.json')

    def _make(self, now_box, **sec):
        base = {'rhythm': True, 'quiet_hours': [23, 8], 'ask_every': 0}
        base.update(sec)
        return wise_one.WiseOne(base, path=self.path, clock=lambda: now_box[0], log=lambda s: None,
                                spawn=lambda fn: fn(), front=lambda: 'Firefox',
                                talker=lambda text, now: {'text': 'Jasne.', 'mood': 'happy'})

    def test_no_plan_before_the_sources_had_their_first_look(self):
        now = [at(2027, 1, 15, 8, 30)]
        w = self._make(now)
        wait = {'items': [], 'error': 'connecting…'}
        w.feed(t3=wait, vik=dict(wait, due=[]))
        self.assertIsNone(w.step())
        w.feed(t3={'items': [], 'working': 0}, vik={'due': []}, panels={'builds': {'items': [], 'error': 'connecting…'}})
        self.assertIsNone(w.step())
        self.assertEqual(w.st['rhythm'], {})
        w.feed(panels={}, t3={'items': [], 'working': 0}, vik={'due': [{'id': 3, 'title': 'Faktura', 'due': now[0] - 9, 'overdue': True}]})
        self.assertIn('Faktura', w.step()['text'])

    def test_what_he_put_off_is_not_counted_again(self):
        now = [at(2027, 1, 15, 8, 0)]
        w = self._make(now)
        w.feed(t3={'items': [], 'working': 0}, vik={'due': [{'id': 3, 'title': 'Faktura', 'due': now[0] - 9, 'overdue': True},
                                                            {'id': 4, 'title': 'Umowa', 'due': now[0] - 9, 'overdue': True}]})
        w.hush('due:3', now[0] - 9, now[0] + 86400, put_off=True)
        text = w.step()['text']
        self.assertIn('1 po terminie (#4 Umowa)', text)
        self.assertNotIn('Faktura', text)
        self.assertEqual(len(w.vik['due']), 2)  # only the plan leaves it out

    def test_what_he_put_off_to_this_day_or_never_answered_is_in_the_plan(self):
        for when, kw in ((at(2027, 1, 15, 9, 0), {'put_off': True}), (at(2027, 1, 16, 9, 0), {})):
            now = [at(2027, 1, 15, 8, 0)]
            w = self._make(now)
            w.feed(t3={'items': [], 'working': 0}, vik={'due': [{'id': 3, 'title': 'Faktura', 'due': now[0] - 9, 'overdue': True}]})
            w.hush('due:3', now[0] - 9, when, **kw)
            self.assertIn('1 po terminie (#3 Faktura)', w.step()['text'])

    def test_all_clear_is_not_said_over_what_was_put_off(self):
        for hour, calm, said in ((8, 'Dziś czysto', 'Poza tym, co odłożone (1 termin), nic pilnego'),
                                 (20, 'domknięte', 'Poza tym, co odłożone (1 termin), nic pilnego nie wisi.')):
            now = [at(2027, 1, 15, hour, 1)]
            w = self._make(now)
            w.feed(t3={'items': [], 'working': 0}, vik={'due': [{'id': 3, 'title': 'Faktura', 'due': now[0] - 9, 'overdue': True}]})
            w.hush('due:3', now[0] - 9, now[0] + 2 * 86400, put_off=True)
            text = w.step()['text']
            self.assertIn(said, text)
            self.assertNotIn(calm, text)

    def test_old_dates_are_said_to_be_old(self):
        doc = rhythm.build('morning', at(2027, 1, 15, 9, 0), t3={'items': []}, vik={
            'due': [{'id': 4, 'title': 'Umowa', 'due': 1, 'overdue': True}], 'error': 'No route to host'})
        self.assertIn('#4 Umowa', doc['text'])
        self.assertIn('Vikunja: brak świeżych danych', doc['text'])

    def test_a_plan_nobody_saw_comes_back(self):
        now = [at(2027, 1, 15, 8, 0)]
        w = self._make(now)
        feed = {'t3': {'items': [], 'working': 0}, 'vik': {'due': []}}
        w.feed(**feed)
        self.assertEqual(w.step()['kind'], 'daily')
        now[0] += 11 * 60
        self.assertIsNone(w.step())  # timed out
        now[0] += 65 * 60
        q = w.step()
        self.assertEqual(q['kind'], 'daily')
        w.answer(q['id'], 'ok')
        now[0] += 3 * 3600 // 2
        self.assertIsNone(w.step())

    def test_rhythm_once_morning_and_evening_survives_restart(self):
        now = [at(2027, 1, 15, 9, 0)]
        w = self._make(now)
        # Waits until at least one collector has fed data
        self.assertIsNone(w.step())
        w.feed(t3={'working': 0, 'items': []}, vik={'due': []})
        q = w.step()
        self.assertEqual(q['kind'], 'daily')
        self.assertEqual(q['head'], 'Plan na dziś')
        # Reply opens talk box and keeps summary visible
        self.assertEqual(w.answer(q['id'], 'reply'), [('talk', None)])
        self.assertEqual(w.step()['id'], q['id'])
        self.assertEqual(w.answer(q['id'], 'ok'), [])
        self.assertIsNone(w.step())

        # Restart in the same morning window: must not repeat
        w2 = self._make(now)
        w2.feed(t3={'working': 0, 'items': []}, vik={'due': []})
        self.assertIsNone(w2.step())

        # Evening window on the same day triggers evening wrap-up once
        now[0] = at(2027, 1, 15, 20, 30)
        q_ev = w2.step()
        self.assertEqual(q_ev['kind'], 'daily')
        self.assertEqual(q_ev['head'], 'Domknięcie dnia')
        w2.answer(q_ev['id'], 'ok')
        w3 = self._make(now)
        w3.feed(t3={'working': 0, 'items': []})
        self.assertIsNone(w3.step())

        # Next morning triggers again
        now[0] = at(2027, 1, 16, 8, 30)
        q_next = w3.step()
        self.assertEqual(q_next['kind'], 'daily')
        self.assertEqual(q_next['head'], 'Plan na dziś')

    def test_short_spoken_say_omits_active_window_and_long_thread_title(self):
        now = [at(2027, 1, 15, 14, 0)]
        w = self._make(now, rhythm=False)
        w.feed(t3={'items': [{'id': 'th1', 'kind': 'question', 'project': 'afterlife',
                              'title': 'Bardzo długi tytuł wątku z detalami', 'run': 'r1'}]})
        q = w.step()
        self.assertEqual(q['kind'], 't3')
        self.assertIn('Firefox', q['text'])  # bubble keeps context
        self.assertIn('Bardzo długi tytuł', q['text'])
        self.assertEqual(q['say'], 'Projekt afterlife: czeka na Twoją odpowiedź.')
        self.assertNotIn('Firefox', q['say'])

    def test_due_and_task_questions_provide_short_spoken_say(self):
        now = [at(2027, 1, 15, 14, 0)]
        w = self._make(now, rhythm=False, propose_every_h=0)
        w.feed(vik={'due': [{'id': 77, 'title': 'Opłacić domenę', 'due': at(2027, 1, 15, 16, 0), 'overdue': False}],
                    'candidates': [{'id': 88, 'title': 'Nowy panel', 'repo': 'Piwnica', 'path': '/tmp/p',
                                    'updated': 'u1', 'priority': 3}]})
        q_due = w.step()
        self.assertEqual(q_due['kind'], 'due')
        self.assertIn('#77', q_due['text'])
        self.assertNotIn('#77', q_due['say'])
        self.assertNotIn('Firefox', q_due['say'])
        self.assertIn('Opłacić domenę', q_due['say'])
        w.answer(q_due['id'], 'skip')

        w.st['triage']['88'] = {'model': 'sonnet', 'ready': True, 'reason': 'Długie uzasadnienie.', 'updated': 'u1'}
        q_task = w.step()
        self.assertEqual(q_task['kind'], 'task')
        self.assertEqual(q_task['say'], 'Projekt Piwnica: Nowy panel. Zaczynamy?')
        self.assertNotIn('Firefox', q_task['say'])
        self.assertNotIn('Długie uzasadnienie', q_task['say'])


if __name__ == '__main__':
    unittest.main()
