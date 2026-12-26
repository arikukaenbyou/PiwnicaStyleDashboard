"""memory_link.py: her memory shared with a server. No network: the server is a fake, the clock is set by
the test and the files live in a temp dir."""
import contextlib
import io
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

from piwnica_dashboard import __main__ as cli
from piwnica_dashboard import memory_link as ml
from piwnica_dashboard import talk
from piwnica_dashboard.collect import afterlife

NOON = time.mktime((2027, 1, 15, 12, 0, 0, 0, 0, -1))  # a Friday, local time
TOKEN = 'lnt_' + 'a' * 43  # the shape of a device token, not one
DOC = {
    'persona': '  Jestem Ktoś z serwera.  ',
    'lessons': ['Mów krótko.', {'text': 'W piątki nie pracuje.'}],
    'summaries': [{'at': ml.stamp(NOON - 86400), 'text': 'Rozmowa o planie tygodnia.'}],
    'recent': [{'at': ml.stamp(NOON - 3600), 'you': 'jak tam serwer?', 'she': 'Stoi.', 'source': 'discord'},
               {'at': ml.stamp(NOON - 1800), 'you': 'z pulpitu', 'she': 'Wiem.', 'source': 'desktop'}],
}


class Server:
    """What MemoryLink is given as `fetch`: keeps the requests, answers a GET with a document, fails on demand."""

    def __init__(self, doc=None):
        self.doc, self.calls, self.fail = DOC if doc is None else doc, [], None

    def __call__(self, url, headers=None, pin=None, timeout=5, method='GET', body=None, max_bytes=None, total=None):
        self.calls.append({'method': method, 'url': url, 'headers': headers, 'timeout': timeout, 'body': body,
                           'max_bytes': max_bytes, 'total': total})
        if self.fail is not None:
            raise self.fail
        return self.doc if method == 'GET' else None

    def sent(self):
        return [c['body'] for c in self.calls if c['method'] == 'POST']


@contextlib.contextmanager
def full_disk(link):
    """No room for the link's state file, whoever writes it; every other file is written as usual."""
    write = talk._write

    def full(path, text):
        if path == link.path:
            raise OSError(28, 'No space left on device')
        write(path, text)

    with mock.patch.object(talk, '_write', full):
        yield


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-link-')
        self.now, self.logs, self.server = NOON, [], Server()
        self.token_file = os.path.join(self.dir, 'luneta.token')
        with open(self.token_file, 'w') as f:
            f.write(TOKEN + '\n')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def link(self, **kw):
        return ml.MemoryLink('https://server.example/', self.token_file, path=os.path.join(self.dir, 'state', 'link.json'),
                             fetch=self.server, clock=lambda: self.now, log=self.logs.append, **kw)

    def memory(self):
        return talk.Memory(os.path.join(self.dir, 'state', 'talk.jsonl'), os.path.join(self.dir, 'state', 'notes.json'))


class TestView(unittest.TestCase):
    def test_the_servers_answer_is_cut_to_what_the_message_takes(self):
        v = ml.view(DOC)
        self.assertEqual((v['persona'], v['lessons']), ('Jestem Ktoś z serwera.', ['Mów krótko.', 'W piątki nie pracuje.']))
        self.assertEqual(v['summaries'], [{'at': NOON - 86400, 'text': 'Rozmowa o planie tygodnia.'}])
        # what this machine sent itself is not read back
        self.assertEqual(v['recent'], [{'at': NOON - 3600, 'you': 'jak tam serwer?', 'she': 'Stoi.', 'source': 'discord',
                                        'where': 'na Discordzie'}])

    def test_only_the_newest_and_never_longer_than_the_limits(self):
        v = ml.view({'persona': 'p' * 20000, 'lessons': [f'lekcja {i} ' + 'x' * 400 for i in range(40)],
                     'summaries': [f'streszczenie {i}' for i in range(5)],
                     'recent': [{'you': f'pytanie {i}', 'she': 'o' * 2000, 'source': 'gdzieś'} for i in range(14)]})
        self.assertEqual((len(v['persona']), len(v['lessons']), max(map(len, v['lessons']))),
                         (talk.PERSONA_MAX, ml.LESSONS, ml.LESSON_MAX))
        self.assertTrue(v['lessons'][0].startswith('lekcja 10 '))
        self.assertEqual(v['summaries'], [{'at': None, 'text': f'streszczenie {i}'} for i in (2, 3, 4)])
        self.assertEqual(([e['you'] for e in v['recent']], {len(e['she']) for e in v['recent']}, v['recent'][0]['where']),
                         ([f'pytanie {i}' for i in range(4, 14)], {ml.SHE_MAX}, 'poza pulpitem'))

    def test_another_shape_is_left_out_and_never_raises(self):
        empty = {'persona': '', 'lessons': [], 'summaries': [], 'recent': []}
        for doc in (None, [], 'tekst', 7, {'persona': 5, 'lessons': 'x', 'summaries': {'a': 1}, 'recent': None},
                    {'lessons': [None, 5, {}, {'text': 7}, '  '], 'summaries': [None, {'at': [], 'text': ''}],
                     'recent': ['x', {}, {'you': 'sam'}, {'you': '', 'she': 'x'}, {'you': 1, 'she': 2}]}):
            with self.subTest(doc=doc):
                self.assertEqual(ml.view(doc), empty)
        v = ml.view({'summaries': [{'at': 'kiedyś', 'text': 'bez daty'}, {'at': True, 'text': 'też'}, {'at': NOON, 'text': 'z'}],
                     'recent': [{'you': 'a', 'she': 'b', 'source': ['discord'], 'at': 'nie data'}]})
        self.assertEqual([s['at'] for s in v['summaries']], [None, None, NOON])
        self.assertEqual(v['recent'], [{'at': None, 'you': 'a', 'she': 'b', 'source': None, 'where': 'poza pulpitem'}])

    def test_a_view_read_again_is_the_same(self):
        v = ml.view(DOC)
        self.assertEqual(ml.view(v), v)
        self.assertEqual(ml.view(json.loads(json.dumps(v))), v)  # the way it comes back from the state file
        # what this machine sent, however the server spells it, on the first reading and on every later one
        self.assertEqual(ml.view({'recent': [{'you': 'a', 'she': 'b', 'source': ' desktop\n'}]})['recent'], [])
        self.assertEqual(len(ml.view({'recent': [{'you': 'a', 'she': 'b', 'source': 's' * 900}]})['recent'][0]['source']), 40)

    def test_a_time_this_machine_cannot_show_is_no_time(self):
        for at in (float('nan'), float('inf'), -1, 1e300, 4102444800, '30000-01-01T00:00:00Z', '9999-12-31T23:59:59Z',
                   '0001-01-01T00:00:00', 'kiedyś', True, [], {}):
            with self.subTest(at=at):
                v = ml.view({'summaries': [{'at': at, 'text': 's'}], 'recent': [{'at': at, 'you': 'a', 'she': 'b'}]})
                self.assertEqual((v['summaries'][0]['at'], v['recent'][0]['at']), (None, None))
                msg = talk.prompt('hej', NOON, recent=v['recent'], summaries=v['summaries'])  # nothing later trips on it
                self.assertIn('[Streszczenia waszych wcześniejszych rozmów]\ns\n', msg)
                self.assertIn('(poza pulpitem)\nWłaściciel: a\nTy: b', msg)

    def test_times_go_out_the_way_the_server_writes_them(self):
        self.assertEqual(ml.stamp(afterlife.iso('2026-01-05T11:00:00Z')), '2026-01-05T11:00:00.000Z')
        self.assertEqual(ml.stamp(1798246137.9), '2026-12-26T00:48:57.900Z')
        self.assertEqual(afterlife.iso(ml.stamp(NOON + 0.25)), NOON + 0.25)


class TestConfig(Tmp):
    def test_off_without_an_address(self):
        self.assertIsNone(ml.from_config({}, log=self.logs.append))
        self.assertIsNone(ml.from_config({'link_url': '  '}, log=self.logs.append))
        self.assertEqual(self.logs, [])

    def test_private_talk_only_over_https_or_to_this_machine(self):
        for url, ok in (('https://server.example', True), ('http://localhost:3000', True), ('http://127.0.0.1', True),
                        ('http://[::1]:8080', True), ('http://server.example', False), ('server.example', False),
                        ('ftp://server.example', False), ('https://', False), ('http://[', False), ('', False)):
            with self.subTest(url=url):
                self.assertEqual(ml.usable(url), ok)
        self.assertIsNone(ml.from_config({'link_url': 'http://server.example'}, log=self.logs.append))
        self.assertIn('has to be https', self.logs[0])

    def test_the_address_gets_the_route(self):
        env = {'XDG_STATE_HOME': os.path.join(self.dir, 'state')}
        link = ml.from_config({'link_url': 'https://server.example/', 'link_token_file': self.token_file, 'link_timeout': 7},
                              log=self.logs.append, env=env, fetch=self.server, clock=lambda: NOON)
        self.assertEqual((link.url, link.timeout, link.path),
                         ('https://server.example/api/luneta/wise-one/memory', 7.0,
                          os.path.join(self.dir, 'state', 'piwnica-dashboard', 'wise-one-link.json')))


class TestPull(Tmp):
    def test_her_memory_is_asked_for_kept_and_not_asked_for_twice_in_a_row(self):
        link = self.link()
        v = link.pull()
        self.assertEqual((v['persona'], len(v['lessons']), len(v['recent'])), ('Jestem Ktoś z serwera.', 2, 1))
        call = self.server.calls[0]
        self.assertEqual((call['method'], call['url'], call['headers'], call['timeout'], call['body']),
                         ('GET', 'https://server.example/api/luneta/wise-one/memory', {'Authorization': f'Bearer {TOKEN}'},
                          4.0, None))
        self.assertEqual((call['max_bytes'], call['total']), (ml.MAX_ANSWER, 8.0))  # an answer somebody waits for
        self.assertEqual(stat.S_IMODE(os.stat(link.path).st_mode), 0o600)
        with open(link.path, encoding='utf-8') as f:
            self.assertNotIn(TOKEN, f.read())
        self.now += ml.FRESH - 1
        self.assertEqual(link.pull(), v)
        self.assertEqual(len(self.server.calls), 1)
        self.now += 2
        self.server.doc = dict(DOC, lessons=['Nowa lekcja.'])
        self.assertEqual(link.pull()['lessons'], ['Nowa lekcja.'])
        self.assertEqual((len(self.server.calls), self.logs, link.status()['error']), (2, [], None))

    def test_while_the_server_is_away_the_last_memory_serves_also_after_a_restart(self):
        self.link().pull()
        self.server.fail = OSError('timed out')
        self.now += 3600
        link = self.link()  # a new run of the dashboard
        self.assertEqual(link.pull()['persona'], 'Jestem Ktoś z serwera.')
        self.assertEqual(self.logs, ['piwnica-dashboard: wise one memory link: OSError: timed out'])
        self.now += ml.RETRY - 1  # no request while it rests, and the trouble is said once
        link.pull()
        self.assertEqual((len(self.server.calls), len(self.logs)), (2, 1))
        self.now += 1
        link.pull()
        self.assertEqual((len(self.server.calls), len(self.logs)), (3, 1))
        self.server.fail = None
        self.now += ml.RETRY
        self.assertEqual(link.pull()['lessons'], ['Mów krótko.', 'W piątki nie pracuje.'])
        self.assertIsNone(link.status()['error'])

    def test_nothing_known_yet_and_the_server_away(self):
        self.server.fail = ValueError('Expecting value')  # not JSON
        self.assertIsNone(self.link().pull())

    def test_a_refusal_of_the_token_ends_the_asking(self):
        link = self.link()
        self.server.fail = OSError('HTTP 403 not the owner')
        self.assertIsNone(link.pull())
        self.now += 10 * 86400
        self.assertIsNone(link.pull())
        self.assertEqual(link.push(self.memory()), 0)
        self.assertEqual(len(self.server.calls), 1)
        self.assertEqual(self.logs, ['piwnica-dashboard: wise one memory link: HTTP 403 not the owner, '
                                     'off until the dashboard restarts'])

    def test_the_token_stays_out_of_the_log_also_when_a_server_repeats_it(self):
        link = self.link()
        self.server.fail = OSError(f'HTTP 400 unknown token {TOKEN}')
        link.pull()
        self.assertEqual(self.logs, ['piwnica-dashboard: wise one memory link: HTTP 400 unknown token <token>'])
        self.assertNotIn(TOKEN, str(link.status()))
        self.server.fail = OSError('HTTP 400 ' + 'x' * 90 + f' {TOKEN}')  # where the message is cut: not a part of it either
        self.now += ml.RETRY_REFUSED
        link.pull()
        self.assertNotIn(TOKEN[:8], self.logs[-1])
        self.assertEqual(len(self.logs), 2)

    def test_a_redirect_is_a_refusal_the_token_goes_nowhere_else(self):
        link = self.link()
        self.server.fail = OSError('HTTP 302')
        link.pull()
        self.now += ml.RETRY_REFUSED - 1
        link.pull()
        self.assertEqual(len(self.server.calls), 1)
        self.now += 1
        link.pull()
        self.assertEqual(len(self.server.calls), 2)

    def test_a_clock_set_back_does_not_silence_the_link(self):
        link = self.link()
        link.pull()
        self.server.fail = OSError('HTTP 404')
        self.now += 60
        link.pull()  # it rests for an hour from this moment
        self.server.fail = None
        self.now -= 30 * 86400  # the clock was a month ahead and was put right
        self.assertEqual(link.pull()['persona'], 'Jestem Ktoś z serwera.')
        # neither "asked a moment ago" nor "resting" by a clock that is gone
        self.assertEqual((len(self.server.calls), link.status()['pulled_at']), (3, self.now))

    def test_a_state_file_somebody_broke_costs_her_no_answer(self):
        path = self.link().path
        os.makedirs(os.path.dirname(path))
        self.server.fail = OSError('away')
        for text in ('nonsense', '[1, 2]',
                     '{"doc": 5, "pulled_at": "wczoraj", "sent_until": [], "sent_mark": 7, "notes_sent": {}}'):
            with self.subTest(text=text):
                with open(path, 'w') as f:
                    f.write(text)
                link = self.link()
                self.assertIsNone(link.pull())
                self.assertEqual((link.status()['pulled_at'], link.status()['sent_until']), (None, None))
                self.now += ml.RETRY
        with open(path, 'w') as f:  # single fields of another shape: the rest is still used
            f.write('{"doc": {"persona": 5, "lessons": "x", "summaries": [{"at": NaN, "text": "s"}], "recent": '
                    '[{"at": 1e300, "you": "a", "she": "b", "source": "discord"}, {"you": 1, "she": 2}, "x"]}, '
                    '"pulled_at": Infinity, "sent_until": -1}')
        link = self.link()
        v = link.pull()
        self.assertEqual(v, {'persona': '', 'lessons': [], 'summaries': [{'at': None, 'text': 's'}],
                             'recent': [{'at': None, 'you': 'a', 'she': 'b', 'source': 'discord', 'where': 'na Discordzie'}]})
        talk.prompt('hej', NOON, recent=v['recent'], summaries=v['summaries'])
        self.assertEqual(link.push(self.memory()), 0)
        self.server.fail = None
        self.now += ml.RETRY
        self.assertEqual(link.pull()['persona'], 'Jestem Ktoś z serwera.')  # and the file is whole again
        self.assertEqual(self.link().status()['lessons'], 2)

    def test_a_server_without_the_route_is_asked_again_in_an_hour(self):
        link = self.link()
        self.server.fail = OSError('HTTP 404')
        link.pull()
        self.now += ml.RETRY_REFUSED - 1
        link.pull()
        self.assertEqual(len(self.server.calls), 1)
        self.now += 1
        link.pull()
        self.assertEqual(len(self.server.calls), 2)
        self.server.fail = OSError('HTTP 429 slow down')  # too often is not a refusal: the short pause
        self.now += ml.RETRY_REFUSED
        link.pull()
        self.now += ml.RETRY
        link.pull()
        self.assertEqual(len(self.server.calls), 4)

    def test_no_token_no_request_and_one_made_later_is_picked_up(self):
        os.remove(self.token_file)
        link = self.link()
        self.assertIsNone(link.pull())
        self.assertEqual(link.push(self.memory()), 0)
        self.assertEqual((self.server.calls, link.status()['token']), ([], False))
        self.assertEqual(self.logs, [f'piwnica-dashboard: wise one memory link: no device token in {self.token_file}'])
        self.assertNotIn(TOKEN, ' '.join(self.logs))
        with open(self.token_file, 'w') as f:
            f.write(TOKEN)
        self.assertEqual(link.pull()['persona'], 'Jestem Ktoś z serwera.')

    def test_a_token_of_another_shape_is_not_sent(self):
        with open(self.token_file, 'w') as f:
            f.write('hasło123')
        self.assertIsNone(self.link().pull())
        self.assertEqual(self.server.calls, [])


class TestPush(Tmp):
    def test_what_was_said_before_the_link_stays_here(self):
        m = self.memory()
        m.add('stare pytanie', 'Stara odpowiedź.', 'happy', NOON - 60)
        link = self.link()
        self.assertEqual((link.push(m), self.server.calls), (0, []))
        m.add('nowe pytanie', 'Nowa odpowiedź.', 'happy', NOON + 5)
        m.learn(['Lubi konkret.'], at=NOON + 5)
        self.now += 6
        self.assertEqual(link.push(m), 1)
        self.assertEqual(self.server.sent(), [{
            'turns': [{'at': ml.stamp(NOON + 5), 'you': 'nowe pytanie', 'she': 'Nowa odpowiedź.'}],
            'notes': [{'at': ml.stamp(NOON + 5), 'text': 'Lubi konkret.'}]}])
        call = self.server.calls[0]
        self.assertEqual((call['method'], call['url'], call['headers']),
                         ('POST', 'https://server.example/api/luneta/wise-one/memory', {'Authorization': f'Bearer {TOKEN}'}))
        self.assertEqual((link.push(m), len(self.server.calls)), (0, 1))  # nothing new: no request

    def test_the_remembered_things_go_again_when_they_change(self):
        m, link = self.memory(), self.link()
        self.assertEqual((link.push(m), self.server.calls), (0, []))  # nothing kept, nothing said: never an empty POST
        m.learn(['Pije yerbę.', 'Lubi konkret.'], at=NOON)
        self.assertEqual(link.push(m), 0)
        m.learn(forget=[1])
        link.push(m)
        link.push(m)
        self.assertEqual([[n['text'] for n in b['notes']] for b in self.server.sent()],
                         [['Pije yerbę.', 'Lubi konkret.'], ['Lubi konkret.']])
        self.assertEqual([b['turns'] for b in self.server.sent()], [[], []])
        m.learn(forget=[1])  # the last one gone: the server has to hear that too
        link.push(m)
        self.assertEqual(self.server.sent()[-1], {'turns': [], 'notes': []})

    def test_what_could_not_be_sent_goes_with_a_later_answer(self):
        m, link = self.memory(), self.link()
        link.begin(m)
        self.server.fail = OSError('HTTP 502')
        m.add('pierwsze', 'Raz.', 'happy', NOON + 1)
        self.now += 2
        self.assertEqual(link.push(m), 0)
        m.add('drugie', 'Dwa.', 'happy', NOON + 10)
        self.now += 10
        self.assertEqual((link.push(m), len(self.server.calls)), (0, 1))  # resting after the failure
        self.server.fail = None
        self.now += ml.RETRY
        self.assertEqual(link.push(m), 2)
        self.assertEqual([t['you'] for t in self.server.sent()[-1]['turns']], ['pierwsze', 'drugie'])
        self.assertEqual(self.logs, ['piwnica-dashboard: wise one memory link: HTTP 502'])

    def test_many_go_in_batches(self):
        m, link = self.memory(), self.link()
        link.begin(m)
        for i in range(45):
            m.add(f'pytanie {i}', 'Tak.', 'happy', NOON + 1 + i)
        self.now += 100
        self.assertEqual(link.push(m), 45)
        self.assertEqual([len(b['turns']) for b in self.server.sent()], [20, 20, 5])
        self.assertEqual(self.server.sent()[1]['turns'][0]['you'], 'pytanie 20')

    def test_a_redirect_is_not_taken_for_sent(self):
        m, link = self.memory(), self.link()
        link.begin(m)
        m.add('pytanie', 'Tak.', 'happy', NOON + 1)
        self.now += 5
        self.server.fail = OSError('HTTP 301')
        self.assertEqual(link.push(m), 0)
        self.server.fail = None
        self.now += ml.RETRY_REFUSED - 1
        self.assertEqual((link.push(m), len(self.server.calls)), (0, 1))
        self.now += 1
        self.assertEqual(link.push(m), 1)
        self.assertEqual([t['you'] for t in self.server.sent()[-1]['turns']], ['pytanie'])

    def test_the_clock_set_back_loses_no_exchange(self):
        m, link = self.memory(), self.link()
        link.begin(m)
        m.add('przed', 'Raz.', 'happy', NOON + 10)
        self.now += 20
        self.assertEqual(link.push(m), 1)
        self.now -= 7200  # the clock goes back two hours
        m.add('po cofnięciu', 'Dwa.', 'happy', self.now)  # earlier than the last one sent, by the clock
        self.assertEqual(link.push(m), 1)
        self.assertEqual([t['you'] for t in self.server.sent()[-1]['turns']], ['po cofnięciu'])
        # found by what was said, so never twice; the time of the last one sent does not go back
        self.assertEqual((link.push(m), self.link().push(m), link.status()['sent_until']), (0, 0, NOON + 10))

    def test_without_the_last_one_sent_in_the_journal_the_time_decides(self):
        m, link = self.memory(), self.link()
        link.begin(m)
        m.add('pierwsze', 'Raz.', 'happy', NOON + 1)
        self.now += 5
        self.assertEqual(link.push(m), 1)
        os.remove(m.log)  # the owner cleared her journal
        m.add('po sprzątaniu', 'Dwa.', 'happy', NOON + 60)
        self.now += 60
        self.assertEqual(link.push(m), 1)
        self.assertEqual([t['you'] for t in self.server.sent()[-1]['turns']], ['po sprzątaniu'])

    def test_a_line_broken_by_hand_is_not_sent_and_holds_nothing_up(self):
        m, link = self.memory(), self.link()
        link.begin(m)
        m.add('dobre', 'Raz.', 'happy', NOON + 1)
        with open(m.log, 'a', encoding='utf-8') as f:
            f.write('{"at": "wczoraj", "you": "bez czasu", "she": "?"}\n{"at": 1e300, "you": "za daleko", "she": "?"}\n'
                    'nonsense\n')
        m.add('też dobre', 'Dwa.', 'happy', NOON + 2)
        with open(m.log, 'a', encoding='utf-8') as f:
            f.write('{"at": null, "you": "ostatnie bez czasu", "she": "?"}\n')
        self.now += 5
        self.assertEqual(link.push(m), 2)
        self.assertEqual([t['you'] for t in self.server.sent()[0]['turns']], ['dobre', 'też dobre'])
        self.assertEqual((link.push(m), len(self.server.calls)), (0, 1))

    def overlapping(self, one, other):
        """Two sendings at once, the second started while the first one's POST is on its way."""
        m = self.memory()
        one.begin(m)
        m.add('pierwsze', 'Raz.', 'happy', NOON + 1)
        m.learn(['stara notatka'], at=NOON + 1)
        self.now += 5
        gate, inside, flying = threading.Event(), threading.Event(), [0, 0]  # in flight now, the most at once

        def slow(url, headers=None, **kw):
            flying[0] += 1
            flying[1] = max(flying)
            inside.set()
            gate.wait(10)
            try:
                return self.server(url, headers, **kw)
            finally:
                flying[0] -= 1

        one.fetch = other.fetch = slow
        first = threading.Thread(target=one.push, args=(m,))
        first.start()
        self.assertTrue(inside.wait(10))  # the first POST is on its way
        m.learn(['nowa notatka'], forget=[1], at=NOON + 2)  # she is told something else meanwhile
        m.add('drugie', 'Dwa.', 'happy', NOON + 3)
        second = threading.Thread(target=other.push, args=(m,))
        second.start()
        second.join(0.3)
        self.assertTrue(second.is_alive())  # it waits for the first
        gate.set()
        first.join(10)
        second.join(10)
        self.assertEqual((first.is_alive(), second.is_alive(), flying), (False, False, [0, 1]))
        sent = self.server.sent()
        self.assertEqual([[t['you'] for t in b['turns']] for b in sent], [['pierwsze'], ['drugie']])
        # the server is left with the newest list of remembered things, not with the one that was slower
        self.assertEqual([[n['text'] for n in b['notes']] for b in sent], [['stara notatka'], ['nowa notatka']])
        self.assertEqual((one.push(m), other.push(m), len(self.server.sent())), (0, 0, 2))

    def test_two_sendings_at_once_go_one_after_the_other(self):
        link = self.link()
        self.overlapping(link, link)  # two answers of the dashboard close to each other

    def test_two_processes_sending_at_once_go_one_after_the_other(self):
        self.overlapping(self.link(), self.link())  # the dashboard and `talk --here`: nothing in common but the files

    def test_asking_does_not_undo_what_another_process_sent(self):
        m, dashboard = self.memory(), self.link()
        dashboard.begin(m)
        dashboard.pull()
        m.add('z terminala', 'Jasne.', 'happy', NOON + 1)
        self.now += ml.FRESH + 1
        self.assertEqual(self.link().push(m), 1)  # `talk --here`: its own process, the same files
        dashboard.pull()  # writes the memory it got next to what the other one wrote, not over it
        with open(dashboard.path, encoding='utf-8') as f:
            st = json.load(f)
        self.assertEqual((st['sent_until'], st['sent_mark'], st['pulled_at']), (NOON + 1, ml.mark(m.all()[-1]), self.now))
        self.assertEqual((dashboard.push(m), len(self.server.sent())), (0, 1))

    def test_what_the_state_file_could_not_take_is_not_sent_twice(self):
        m, link = self.memory(), self.link()
        link.begin(m)
        m.add('pytanie', 'Tak.', 'happy', NOON + 1)
        self.now += 5
        with full_disk(link):
            self.assertEqual(link.push(m), 1)
            self.assertEqual((link.push(m), len(self.server.sent())), (0, 1))  # this run still knows
            self.assertIn('cannot write', link.status()['error'])
            self.now += ml.FRESH + 1
            link.pull()
        self.assertEqual(len([s for s in self.logs if 'cannot write' in s]), 1)  # said once
        self.link().pull(fresh=0)  # another process asks meanwhile: it writes the memory it got, nothing of what was sent
        self.assertEqual((link.push(m), len(self.server.sent())), (0, 1))  # ... so what this one knows still holds
        m.add('następne', 'Tak.', 'happy', NOON + 50)
        self.now += 50
        self.assertEqual(link.push(m), 1)  # the disk is back: what was owed is written with the rest
        self.assertEqual([t['you'] for t in self.server.sent()[-1]['turns']], ['następne'])
        self.assertIsNone(link.status()['error'])
        self.assertEqual((self.link().push(m), self.link().status()['recent']), (0, 1))  # another process reads it there

    def test_what_could_not_be_written_gives_way_to_what_another_process_wrote_since(self):
        m, dashboard = self.memory(), self.link()
        dashboard.begin(m)
        m.add('pierwsze', 'Raz.', 'happy', NOON + 1)
        self.now += 5
        with full_disk(dashboard):
            self.assertEqual(dashboard.push(m), 1)  # sent; how far she got is known to this process alone
        m.add('drugie', 'Dwa.', 'happy', NOON + 6)
        self.now += 5
        # `talk --here` goes by the file: 'pierwsze' once more (the server takes an exchange twice) and 'drugie'
        self.assertEqual(self.link().push(m), 2)
        # the file moved on past what the dashboard had kept for itself: nothing goes a third time
        self.assertEqual((dashboard.push(m), len(self.server.sent())), (0, 2))
        self.assertEqual(dashboard.status()['sent_until'], NOON + 6)
        self.now += ml.FRESH + 1
        dashboard.pull()  # and its next write does not put the file back
        with open(dashboard.path, encoding='utf-8') as f:
            st = json.load(f)
        self.assertEqual((st['sent_until'], st['sent_mark'], st['pulled_at']), (NOON + 6, ml.mark(m.all()[-1]), self.now))

    def test_where_the_link_starts_is_what_the_file_took_first(self):
        m = self.memory()
        m.add('dawne', 'Tak.', 'happy', NOON - 100)
        dashboard = self.link()
        with full_disk(dashboard):
            dashboard.begin(m)  # the first link ever, and where it starts is known to this process alone
        self.assertEqual(dashboard.status()['sent_until'], NOON - 100)
        m.add('nowsze', 'Tak.', 'happy', NOON - 50)
        terminal = self.link()  # `talk --here` finds no file: for it the link starts now, and that is written
        terminal.begin(m)
        self.assertEqual(dashboard.status()['sent_until'], NOON - 50)  # one start for both, the one in the file
        m.add('pytanie', 'Tak.', 'happy', NOON + 1)
        self.now += 5
        self.assertEqual(dashboard.push(m), 1)
        self.assertEqual([t['you'] for t in self.server.sent()[-1]['turns']], ['pytanie'])
        self.assertEqual((terminal.push(m), len(self.server.sent())), (0, 1))

    def lost_under_a_running_dashboard(self, lose):
        m, link = self.memory(), self.link()
        link.begin(m)
        m.learn(['pije herbatę'], at=NOON)
        m.add('pierwsze', 'Raz.', 'happy', NOON + 1)
        self.now += 5
        self.assertEqual(link.push(m), 1)
        lose(link.path)
        self.now += ml.FRESH + 1
        self.assertEqual(link.pull()['lessons'], ['Mów krótko.', 'W piątki nie pracuje.'])  # asked, and written down
        m.add('drugie', 'Dwa.', 'happy', NOON + 50)
        self.now += 5
        self.assertEqual(link.push(m), 1)  # not a first link: 'drugie' was not "said before it"
        self.assertEqual([[t['you'] for t in b['turns']] for b in self.server.sent()], [['pierwsze'], ['drugie']])
        with open(link.path, encoding='utf-8') as f:
            st = json.load(f)
        self.assertEqual((st['sent_until'], st['sent_mark'], st['pulled_at'], len(st['doc']['lessons'])),
                         (NOON + 50, ml.mark(m.all()[-1]), NOON + 5 + ml.FRESH + 1, 2))
        # the file is whole again: another process finds nothing left to send, not even her remembered things
        self.assertEqual((self.link().push(m), len(self.server.sent())), (0, 2))

    def test_a_state_file_removed_under_a_running_dashboard_is_written_again_whole(self):
        self.lost_under_a_running_dashboard(os.remove)

    def test_a_state_file_broken_under_a_running_dashboard_is_written_again_whole(self):
        def scribble(path):
            with open(path, 'w', encoding='utf-8') as f:
                f.write('{"doc": ')

        self.lost_under_a_running_dashboard(scribble)

    def test_what_another_process_sent_is_not_sent_again(self):
        m, dashboard = self.memory(), self.link()
        dashboard.begin(m)
        m.add('z terminala', 'Jasne.', 'happy', NOON + 1)
        self.now += 2
        self.assertEqual(self.link().push(m), 1)  # `talk --here`: its own process, the same files
        self.assertEqual((dashboard.push(m), len(self.server.calls)), (0, 1))
        m.add('z dymka', 'Tak.', 'happy', NOON + 5)
        self.now += 5
        self.assertEqual(dashboard.push(m), 1)
        self.assertEqual([t['you'] for t in self.server.sent()[-1]['turns']], ['z dymka'])


class Done:
    def __init__(self, stdout):
        self.stdout, self.returncode, self.stderr = stdout, 0, ''


class TestTalkerWithALink(Tmp):
    def setUp(self):
        super().setUp()
        self.env = {'XDG_RUNTIME_DIR': os.path.join(self.dir, 'run'), 'XDG_STATE_HOME': os.path.join(self.dir, 'state')}

    def journal(self):
        return talk.Memory(talk.log_path(self.env), talk.notes_path(self.env))

    def talker(self, link, **sec):
        self.asked = []

        def run(cmd, **kw):
            self.asked.append((cmd, kw))
            return Done(self.out)

        self.out = json.dumps({'structured_output': {'text': 'Pamiętam.', 'mood': 'happy'}})
        return talk.Talker(sec, facts=lambda now: [], run=run, clock=lambda: self.now, log=self.logs.append, env=self.env,
                           link=link, spawn=lambda fn: fn())

    def system(self):
        cmd = self.asked[-1][0]
        with open(cmd[cmd.index('--system-prompt-file') + 1], encoding='utf-8') as f:
            return f.read()

    def test_what_the_server_knows_joins_the_message_and_the_exchange_goes_back(self):
        self.journal().add('rano na pulpicie', 'Dzień dobry.', 'happy', NOON - 7200)  # before the link: it stays here
        t = self.talker(self.link())
        self.now += 10
        r = t.answer('o czym gadaliśmy na Discordzie?')
        self.assertEqual(r['text'], 'Pamiętam.')
        msg = self.asked[0][1]['input']
        self.assertIn('[Lekcje, które przyjęłaś wcześniej]\n- Mów krótko.\n- W piątki nie pracuje.', msg)
        self.assertIn('[Streszczenia waszych wcześniejszych rozmów]\n(wczoraj 12:00) Rozmowa o planie tygodnia.', msg)
        # one conversation in the order it was held, the place said for what was not here
        self.assertIn('(dziś 10:00)\nWłaściciel: rano na pulpicie\nTy: Dzień dobry.\n\n'
                      '(dziś 11:00, na Discordzie)\nWłaściciel: jak tam serwer?\nTy: Stoi.', msg)
        self.assertNotIn('z pulpitu', msg)
        system = self.system()
        self.assertTrue(system.startswith('Jestem Ktoś z serwera.\n\nRozmawiasz'))  # no persona_file: hers from the server
        self.assertIn('Masz jedną pamięć na pulpicie i poza nim.', system)
        self.assertEqual(self.server.sent(), [{
            'turns': [{'at': ml.stamp(NOON + 10), 'you': 'o czym gadaliśmy na Discordzie?', 'she': 'Pamiętam.'}], 'notes': []}])
        self.assertEqual(self.logs, ['piwnica-dashboard: wise one talk on claude-sonnet-5-6: happy'])

    def test_the_persona_file_wins_over_the_servers(self):
        p = os.path.join(self.dir, 'persona.md')
        with open(p, 'w', encoding='utf-8') as f:
            f.write('Jestem Ktoś z pliku.')
        self.talker(self.link(), persona_file=p).answer('hej')
        self.assertTrue(self.system().startswith('Jestem Ktoś z pliku.\n\nRozmawiasz'))

    def test_the_newest_of_both_places_within_talk_history(self):
        self.server.doc = {'recent': [{'at': ml.stamp(NOON - 100 + i), 'you': f'discord {i}', 'she': 'ok', 'source': 'discord'}
                                      for i in range(4)]}
        self.journal().add('pulpit dawno', 'ok', 'happy', NOON - 500)
        self.journal().add('pulpit przed chwilą', 'ok', 'happy', NOON - 97.5)
        t = self.talker(self.link(), talk_history=3)
        t.answer('i co?')
        msg = self.asked[0][1]['input']
        self.assertEqual([w in msg for w in ('pulpit dawno', 'discord 0', 'discord 1', 'discord 2', 'pulpit przed chwilą',
                                             'discord 3')], [False, False, False, True, True, True])
        self.assertLess(msg.index('discord 2'), msg.index('pulpit przed chwilą'))
        self.assertLess(msg.index('pulpit przed chwilą'), msg.index('discord 3'))

    def test_without_the_server_she_answers_from_what_is_here(self):
        self.server.fail = OSError('Connection refused')
        t = self.talker(self.link())
        self.assertEqual(t.answer('hej')['text'], 'Pamiętam.')
        self.assertEqual(self.asked[0][1]['input'], '[Właściciel mówi teraz]\nhej\n')
        self.assertTrue(self.system().startswith(talk.DEFAULT_PERSONA))
        self.assertEqual(len(self.server.calls), 1)  # the pull failed: nothing is sent while the link rests
        self.server.fail = None
        self.now += ml.RETRY
        t.answer('jesteś?')
        self.assertEqual([t['you'] for t in self.server.sent()[-1]['turns']], ['hej', 'jesteś?'])

    def test_odd_times_from_the_server_cost_no_answer(self):
        self.server.doc = {'summaries': [{'at': 1e300, 'text': 'Kiedyś.'}],
                           'recent': [{'at': float('nan'), 'you': 'a', 'she': 'b', 'source': 'discord'}]}
        t = self.talker(self.link())
        self.assertEqual(t.answer('hej')['text'], 'Pamiętam.')
        msg = self.asked[0][1]['input']
        self.assertIn('[Streszczenia waszych wcześniejszych rozmów]\nKiedyś.\n', msg)
        self.assertIn('(na Discordzie)\nWłaściciel: a\nTy: b', msg)
        self.assertEqual(self.talker(self.link()).answer('i znowu')['text'], 'Pamiętam.')  # also from the kept copy

    def test_an_answer_that_failed_sends_nothing(self):
        t = self.talker(self.link())
        self.out = 'to nie JSON'
        self.assertIsNone(t.answer('hej')['text'])
        self.assertEqual(self.server.sent(), [])

    def test_the_link_comes_from_the_configuration(self):
        wise = mock.Mock(limits=[])
        self.assertIsNone(talk.Talker.for_wise({}, wise, env=self.env).link)
        t = talk.Talker.for_wise({'link_url': 'https://server.example', 'link_token_file': self.token_file}, wise,
                                 env=self.env, log=self.logs.append)
        self.assertEqual(t.link.url, 'https://server.example/api/luneta/wise-one/memory')
        self.assertEqual(t.link.path, os.path.join(self.dir, 'state', 'piwnica-dashboard', 'wise-one-link.json'))
        self.assertIsNone(talk.Talker.for_wise({'link_url': 'http://server.example'}, wise, env=self.env,
                                               log=self.logs.append).link)


class TestCli(Tmp):
    def run_cli(self, *args, config='[wise_one]\nenabled = true\n'):
        cfg = os.path.join(self.dir, 'config.toml')
        with open(cfg, 'w') as f:
            f.write(config)
        out = io.StringIO()
        env = {'XDG_RUNTIME_DIR': os.path.join(self.dir, 'run'), 'XDG_STATE_HOME': os.path.join(self.dir, 'state')}
        with mock.patch.dict(os.environ, env), mock.patch.object(ml, 'send_json', self.server), \
                contextlib.redirect_stdout(out):
            code = cli.main(['--config', cfg, 'talk', *args])
        return code, out.getvalue()

    def linked(self):
        return f'[wise_one]\nenabled = true\nlink_url = "https://server.example"\nlink_token_file = "{self.token_file}"\n'

    def test_memory_says_the_link_is_off(self):
        code, out = self.run_cli('--memory')
        self.assertEqual(code, 0)
        self.assertIn('memory link: off', out)
        self.assertEqual(self.server.calls, [])

    def test_memory_shows_what_the_server_gave(self):
        code, out = self.run_cli('--memory', config=self.linked())
        self.assertEqual(code, 0)
        self.assertIn('memory link: https://server.example/api/luneta/wise-one/memory\n', out)
        self.assertIn('persona 22 characters, 2 lessons, 1 summaries, 1 exchanges held elsewhere', out)
        self.assertNotIn(TOKEN, out)
        self.server.fail = OSError('HTTP 404')
        self.assertIn('trouble: HTTP 404', self.run_cli('--memory', config=self.linked())[1])

    def test_here_uses_her_linked_memory_sends_the_exchange_and_leaves_no_file(self):
        asked = []

        def run(cmd, **kw):
            with open(cmd[cmd.index('--system-prompt-file') + 1], encoding='utf-8') as f:
                asked.append((f.read(), kw['input']))
            return Done(json.dumps({'structured_output': {'text': 'Pamiętam.', 'mood': 'happy', 'remember': ['Pije yerbę.']}}))

        config = self.linked() + f'context = false\nt3_home = "{self.dir}/t3"\n'
        with mock.patch.object(talk.subprocess, 'run', run):
            code, out = self.run_cli('--here', 'co', 'pamiętasz?', config=config)
        self.assertEqual((code, out), (0, '[happy] Pamiętam.\nZapisane w pamięci: Pije yerbę.\n'))
        system, msg = asked[0]
        self.assertTrue(system.startswith('Jestem Ktoś z serwera.'))
        self.assertIn(', na Discordzie)\nWłaściciel: jak tam serwer?\nTy: Stoi.', msg)  # the clock here is the real one
        self.assertEqual([c['method'] for c in self.server.calls], ['GET', 'POST'])
        sent = self.server.sent()[0]
        self.assertEqual(([(t['you'], t['she']) for t in sent['turns']], [n['text'] for n in sent['notes']]),
                         ([('co pamiętasz?', 'Pamiętam.')], ['Pije yerbę.']))
        self.assertEqual(os.listdir(os.path.join(self.dir, 'run', 'piwnica-dashboard')), [])  # her prompt went with the run
        self.assertNotIn(TOKEN, out)

    def test_forgetting_tells_the_server(self):
        env = {'XDG_STATE_HOME': os.path.join(self.dir, 'state')}
        talk.Memory(talk.log_path(env), talk.notes_path(env)).learn(['Lubi konkret.', 'Pije yerbę.'], at=NOON)
        self.assertEqual(self.run_cli('--forget', '1', config=self.linked())[0], 0)
        self.assertEqual([[n['text'] for n in b['notes']] for b in self.server.sent()], [['Pije yerbę.']])
        self.assertEqual(self.run_cli('--forget', '9', config=self.linked())[0], 1)
        self.assertEqual(len(self.server.calls), 1)


if __name__ == '__main__':
    unittest.main()
