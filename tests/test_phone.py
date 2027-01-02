"""phone.py: who gets in, what the phone may ask, what of it reaches the talker. The server listens on a free
port of the loopback; no model is called."""
import contextlib
import http.client
import io
import json
import os
import re
import socket
import stat
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from piwnica_dashboard import __main__ as cli
from piwnica_dashboard import actions, phone, talk
from tests.test_talk import NOON, Done, Tmp, reply

DOC = (Path(__file__).resolve().parent.parent / 'docs' / 'CONTRACT.md').read_text(encoding='utf-8')


def example(name):
    return json.loads(re.search(rf'<!-- przyklad: {name} -->\n```json\n(.*?)\n```', DOC, re.S)[1])


class TestSmall(unittest.TestCase):
    def test_the_address_to_listen_on(self):
        self.assertEqual(phone.listen_at('192.0.2.7'), ('192.0.2.7', phone.PORT))
        self.assertEqual(phone.listen_at(' 192.0.2.7:9000 '), ('192.0.2.7', 9000))
        for bad in ('', None, 'dom.example', '192.0.2.7:x', '192.0.2.300'):
            self.assertIsNone(phone.listen_at(bad), bad)

    def test_only_private_addresses(self):
        self.assertTrue(all(map(phone.private, ('10.0.0.2', '172.16.0.9', '127.0.0.1'))))
        self.assertFalse(any(map(phone.private, ('8.8.8.8', '0.0.0.0', 'x', ''))))

    def test_the_name_of_a_model(self):
        self.assertEqual([phone.label(m) for m in phone.MODELS], [
            'Gemini 4 Neon (low)', 'Gemini 4 Neon (medium)', 'Gemini 4 Neon (high)',
            'Sonnet 5.6', 'Opus 5.6', 'Haiku 5.5', 'Fable 5.2',
        ])
        self.assertEqual(phone.label('claude-opus-6'), 'Opus 6')
        self.assertEqual(phone.label('gemini-4-neon-low'), 'Gemini 4 Neon (low)')
        self.assertEqual(phone.label('gemini-4-neon'), 'Gemini 4 Neon')
        self.assertEqual(phone.label('moj-model'), 'moj-model')

    def test_the_pairing_link(self):
        self.assertEqual(phone.pair_link('http://192.0.2.7:8791', 'a-b_c'),
                         'companion://wise-one?url=http%3A%2F%2F192.0.2.7%3A8791&token=a-b_c')

    def test_off_without_an_address(self):
        said = []
        self.assertIsNone(phone.Phone.from_config({}, None, None, None, said.append))
        self.assertIsNone(phone.Phone.from_config({'phone_listen': 'dom'}, None, None, None, said.append))
        self.assertEqual(len(said), 1)


class Served(Tmp):
    """A phone server with a talker that calls nothing."""

    def setUp(self):
        super().setUp()
        self.sec = {'phone_listen': '127.0.0.1:0', 'phone_token_file': os.path.join(self.dir, 'keys', 'phone.token'),
                    'claude': 'claude', 'talk_model': 'claude-sonnet-5-6'}
        self.env = {'XDG_STATE_HOME': os.path.join(self.dir, 'state'), 'XDG_RUNTIME_DIR': os.path.join(self.dir, 'run')}
        self.calls, self.out, self.logged = [], Done(reply('Masz jedno.', 'proud')), []

        def run(cmd, **kw):
            with open(cmd[cmd.index('--system-prompt-file') + 1], encoding='utf-8') as f:
                self.calls.append(SimpleNamespace(cmd=cmd, msg=kw['input'], system=f.read()))
            return self.out
        self.talker = talk.Talker(self.sec, facts=lambda now: ['Teraz: piątek.'], run=run, clock=lambda: NOON, env=self.env,
                                  log=self.logged.append, tag='phone')
        self.phone = phone.Phone(self.sec, self.talker.answer, self.logged.append)
        self.server = phone.Server(('127.0.0.1', 0), self.phone)
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.token = phone.new_token(self.sec)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def http(self, path, doc=None, token=None, raw=None, **headers):
        data = raw if raw is not None else None if doc is None else json.dumps(doc).encode()
        req = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}{path}', data=data, headers={
            'Authorization': f'Bearer {self.token if token is None else token}', **headers})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)


class TestServer(Served):
    def test_nobody_gets_in_without_the_token(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.sec['phone_token_file']).st_mode), 0o600)
        for bad in ('zly', '', self.token + 'x', 'ż'.encode().decode('latin-1')):
            for path, doc in (('/wise-one/status', None), ('/wise-one/talk', {'said': 'hej'}), ('/nic', None)):
                code, got = self.http(path, doc, token=bad)
                self.assertEqual((code, got['error']), (401, 'bad_token'))
        old, self.token = self.token, phone.new_token(self.sec)  # a new one locks the old phone out at once
        self.assertEqual(self.http('/wise-one/status', token=old)[0], 401)
        self.assertEqual(self.http('/wise-one/status')[0], 200)
        os.remove(self.sec['phone_token_file'])  # and no file lets nobody in, an empty token neither
        self.assertEqual(self.http('/wise-one/status', token='')[0], 401)
        self.assertEqual(self.calls, [])

    def test_nobody_gets_in_from_the_internet(self):
        with mock.patch.object(phone, 'private', return_value=False):
            self.assertEqual(self.http('/wise-one/talk', {'said': 'hej'})[0], 403)
        self.assertEqual(self.calls, [])

    def test_the_example_in_the_contract(self):
        status = self.http('/wise-one/status')
        self.assertEqual(status, (200, example('phone-status')))
        want = example('phone-answer')
        self.out = Done(json.dumps({'structured_output': {k: want[k] for k in ('text', 'mood', 'actions')}, 'duration_ms': want['ms']}))
        self.assertEqual(self.http('/wise-one/talk', example('phone-talk')), (200, want))

    def test_what_reaches_the_model(self):
        self.talker.memory.add('Co na biurku?', 'Kubek.', 'happy', NOON - 600)
        self.http('/wise-one/talk', {'said': 'Co mam?', 'rules': 'SCIAGA', 'context': 'EKRAN', 'model': 'claude-opus-5-6'})
        call = self.calls[0]
        self.assertEqual(call.cmd[call.cmd.index('--model') + 1], 'claude-opus-5-6')
        self.assertIn('telefonu', call.system)
        self.assertIn('SCIAGA', call.system)
        self.assertNotIn('nad Twoją głową', call.system)  # the desktop's rules
        self.assertIn('telefon milczy, dopóki właściciel sam nie napisze', call.system)
        for part in ('Teraz: piątek.', 'EKRAN', 'na pulpicie)', 'Kubek.', 'Co mam?'):
            self.assertIn(part, call.msg)
        self.assertNotIn('Co mam?', ' '.join(call.cmd))  # the command line is readable by every process
        shape = json.loads(call.cmd[call.cmd.index('--json-schema') + 1])
        self.assertIn('actions', shape['properties'])
        self.assertNotIn('action', shape['properties'])

    def test_one_memory_with_the_desktop(self):
        self.out = Done(reply('Zapamiętam.', remember=['Lubi herbatę.']))
        self.assertEqual(self.http('/wise-one/talk', {'said': 'Lubię herbatę.'})[1]['note'], 'Zapisane w pamięci: Lubi herbatę.')
        self.assertEqual(self.talker.memory.all()[-1]['where'], 'w telefonie')
        desk = talk.Talker(self.sec, run=self.talker.run, clock=lambda: NOON + 60, env=self.env, log=lambda s: None)
        desk.answer('A teraz?')
        self.assertIn('w telefonie)\nWłaściciel: Lubię herbatę.', self.calls[-1].msg)
        self.assertIn('1. Lubi herbatę.', self.calls[-1].msg)
        self.assertIn('nad Twoją głową', self.calls[-1].system)
        self.assertNotEqual(desk._system_path(), self.talker._system_path())  # both run in one process

    def test_a_long_answer_is_short_in_the_journal(self):
        self.out = Done(reply('a' * 9000))
        self.assertEqual(len(self.http('/wise-one/talk', {'said': 'Opowiedz.'})[1]['text']), phone.TEXT_MAX)
        self.assertEqual(len(self.talker.memory.all()[-1]['she']), talk.TEXT_MAX)

    def test_the_end_of_the_connection_is_announced(self):
        c = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        self.addCleanup(c.close)
        c.request('GET', '/wise-one/status', headers={'Authorization': f'Bearer {self.token}'})
        r = c.getresponse()
        r.read()
        self.assertEqual(r.getheader('Connection'), 'close')

    def test_voice_mode_adds_concise_voice_rules(self):
        code, _ = self.http('/wise-one/talk', {'said': 'Jak tam dzień?', 'voice': True})
        self.assertEqual(code, 200)
        self.assertIn('Tryb rozmowy głosowej', self.calls[-1].system)
        self.assertEqual(self.http('/wise-one/talk', {'said': 'Hej', 'voice': 'tak'})[0], 400)

    def test_requests_that_make_no_sense(self):
        for doc in ({}, {'said': '  '}, {'said': 5}, [], {'said': 'hej', 'context': {}}, {'said': 'hej', 'model': 'gpt'}):
            self.assertEqual(self.http('/wise-one/talk', doc)[0], 400, doc)
        self.assertEqual(self.http('/wise-one/talk', raw=b'{')[0], 400)
        self.assertEqual(self.http('/wise-one/talk', raw=b'x' * (phone.BODY_MAX + 1))[0], 413)
        self.assertEqual(self.http('/v1/chat/completions', {'said': 'hej'})[0], 404)
        self.assertEqual(self.calls, [])

    def test_claude_in_trouble(self):
        self.out = Done('', 1, 'limit reached')
        code, got = self.http('/wise-one/talk', {'said': 'hej'})
        self.assertEqual((code, got['error']), (503, 'no_answer'))
        self.assertIn('limit reached', got['message'])
        with mock.patch.object(self.phone, 'answer', side_effect=RuntimeError('sekret')):
            code, got = self.http('/wise-one/talk', {'said': 'hej'})
        self.assertEqual((code, got['error']), (500, 'internal'))
        self.assertNotIn('sekret', got['message'])

    def test_one_question_at_a_time(self):
        with self.phone.one:
            self.assertEqual(self.http('/wise-one/talk', {'said': 'hej'})[0], 429)
        self.assertEqual(self.http('/wise-one/talk', {'said': 'hej'})[0], 200)

    def test_idle_connections_do_not_pile_up(self):
        def dial():
            s = socket.create_connection(('127.0.0.1', self.server.server_port), timeout=5)
            self.addCleanup(s.close)
            return s
        idle = [dial() for _ in range(phone.CONNECTIONS)]  # nobody says a word: each holds one thread
        self.assertEqual(dial().recv(1), b'')  # one too many is closed at once
        for s in idle:
            s.close()
        for _ in range(200):  # and there is room again when they go
            if self.server.room._value == phone.CONNECTIONS:
                break
            time.sleep(0.01)
        self.assertEqual(self.http('/wise-one/status')[0], 200)

    def test_two_answers_at_once_forget_what_each_of_them_meant(self):
        self.talker.memory.learn(['pierwsza', 'druga'], at=NOON)
        run = self.talker.run

        def slow(cmd, **kw):  # the desktop drops the first one while the phone's answer is being made
            self.talker.memory.learn(forget=[1])
            return run(cmd, **kw)
        self.talker.run, self.out = slow, Done(reply('Dobrze.', forget=[1]))
        self.assertIsNone(self.http('/wise-one/talk', {'said': 'zapomnij pierwszą'})[1]['note'])
        self.assertEqual([n['text'] for n in self.talker.memory.notes()], ['druga'])

    def test_nothing_said_is_in_the_log(self):
        self.http('/wise-one/talk', {'said': 'tajne pytanie', 'context': 'tajny ekran'})
        self.assertTrue(self.logged)
        self.assertNotIn('tajn', ' '.join(self.logged))
        self.assertNotIn(self.token, ' '.join(self.logged))


class TestLife(Served):
    def test_it_waits_for_the_address_and_ends_when_told(self):
        tries, up = [], threading.Event()
        real = phone.Server

        def server(at, owner):
            tries.append(at)
            if len(tries) == 1:
                raise OSError(99, 'Cannot assign requested address')
            up.set()
            return real(at, owner)
        with mock.patch.object(phone, 'Server', server), mock.patch.object(phone, 'RETRY', 0.01):
            p = phone.Phone(self.sec, None, self.logged.append).start()
            self.assertTrue(up.wait(5))
            thread = next(t for t in threading.enumerate() if t.name == 'wise-one-phone')
            p.close()  # may well come before the server is there
            thread.join(5)
            self.assertFalse(thread.is_alive())
            p = phone.Phone(self.sec, None, self.logged.append).start()
            while p.server is None:
                time.sleep(0.01)
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f'http://127.0.0.1:{p.server.server_port}/wise-one/status', timeout=5)
            e.exception.close()
            self.assertEqual(e.exception.code, 401)
            thread = next(t for t in threading.enumerate() if t.name == 'wise-one-phone')
            p.close()
            thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_the_command_shows_the_code_and_keeps_the_token_to_itself(self):
        cfg, runs = {'wise_one': dict(self.sec, phone_listen='192.0.2.7',
                                      phone_station_token_file=os.path.join(self.dir, 'keys', 'station.token'))}, []

        def go(new, stacja=False):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch('shutil.which', return_value='/usr/bin/qrencode'), \
                    mock.patch('subprocess.run', side_effect=lambda cmd, **kw: runs.append((cmd, kw['input'].decode()))):
                self.assertEqual(cli.cmd_phone(SimpleNamespace(new=new, stacja=stacja), cfg), 0)
            return out.getvalue()
        said = go(False)
        self.assertIn(self.token, runs[0][1])
        self.assertNotIn(self.token, said + ' '.join(runs[0][0]))
        self.assertIn('http://192.0.2.7:8791', said)
        go(True)
        main_tok = phone.read_token(self.sec)
        self.assertNotEqual(main_tok, self.token)
        # Station token is independent and rotating it does not break the main phone token.
        st_said = go(False, stacja=True)
        st_tok = phone.read_station_token(cfg['wise_one'])
        self.assertTrue(st_tok)
        self.assertIn('stacja', st_said)
        self.assertIn('role=stacja', runs[-1][1])
        go(True, stacja=True)
        self.assertNotEqual(phone.read_station_token(cfg['wise_one']), st_tok)
        self.assertEqual(phone.read_token(self.sec), main_tok)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.cmd_phone(SimpleNamespace(new=False, stacja=False), {'wise_one': {}}), 1)


class TestPermissionsAndStation(Tmp):
    """Auto-actions with undo, cap of 2, confirmation-only actions, thread model override, double-tap, station token."""

    def setUp(self):
        super().setUp()
        from piwnica_dashboard import wise_one as wo
        self.repos = os.path.join(self.dir, 'repos')
        os.makedirs(os.path.join(self.repos, 'Luneta', '.git'))
        self.lights_turned = []
        self.closed_tasks = []
        self.sent_threads = []
        self.rerun_builds = []
        self.launched = []
        self.notes_added = []
        self.next_task_id = 100

        class FakeLights:
            items = [{'id': 'light.biurko', 'name': 'Biurko', 'area': 'Pokój', 'state': 'off'}]
            error = None

            def look(s):
                pass

            def look_async(s):
                pass

            def turn(s, lid, on):
                self.lights_turned.append((lid, on))
                s.items[0]['state'] = 'on' if on else 'off'
                return {'ok': True}

        class FakeGen:
            def topic_names(s):
                return ['wise-one']

            def snapshot(s, background=False):
                return {'sessions': [], 'topics': [{'topic': 'wise-one', 'count': 1, 'at': 'now', 'summary': 'ok'}], 'error': None}

            def add_note(s, topic, text):
                self.notes_added.append((topic, text))
                return {'ok': True, 'topic': topic}

        self.sec = {
            'phone_listen': '127.0.0.1:0',
            'phone_token_file': os.path.join(self.dir, 'keys', 'phone.token'),
            'phone_station_token_file': os.path.join(self.dir, 'keys', 'station.token'),
            'repos_dir': self.repos,
            'vikunja_url': 'https://v',
            'claude': 'claude',
            'talk_model': 'claude-sonnet-5-6',
            'auto_actions': ['light', 'remind', 'task', 'genesis_note'],
        }
        self.env = {'XDG_STATE_HOME': os.path.join(self.dir, 'state'), 'XDG_RUNTIME_DIR': os.path.join(self.dir, 'run')}

        def make_task(a):
            self.next_task_id += 1
            return {'id': self.next_task_id, 'link': f'https://v/tasks/{self.next_task_id}'}

        self.wise = wo.WiseOne(
            self.sec, path=os.path.join(self.dir, 'state', 'wise-one.json'), clock=lambda: NOON, log=lambda s: None,
            front=lambda: None, lights=FakeLights(), gen=FakeGen(), tasker=make_task,
            task_closer=lambda tid, done=True: (self.closed_tasks.append((tid, done)), {'ok': True, 'id': tid})[1],
            thread_sender=lambda tid, msg: (self.sent_threads.append((tid, msg)), {'ok': True})[1],
            build_rerunner=lambda fn, rid: (self.rerun_builds.append((fn, rid)), {'ok': True})[1],
            launcher=lambda task, spec, why: (self.launched.append((task, spec['model'])), {'thread': 'th-new'})[1],
        )
        self.wise.feed(
            t3={'items': [], 'threads': [{'id': 'th-42', 'title': 'Fix bug', 'project': 'Luneta', 'status': 'completed'}]},
            vik={'due': [{'id': 55, 'title': 'Zrób zakupy', 'due': NOON + 3600, 'overdue': False}], 'candidates': [], 'projects': {'Inbox': 1}, 'error': None},
            panels={'builds': {'items': [{'repo': 'afterlife', 'full_name': 'ariku/afterlife', 'name': 'Afterlife', 'run_id': 99, 'status': 'failure', 'workflow': 'ci.yml', 'ref': 'main'}]}},
        )
        self.reply_doc = {'text': 'Jasne.', 'mood': 'happy', 'home_actions': []}
        self.week_pct, self.now, self.takes = None, NOON, 0
        self.calls = []

        def run(cmd, **kw):
            self.calls.append(cmd)
            self.now += self.takes
            return Done(json.dumps({'structured_output': self.reply_doc, 'duration_ms': 120}))

        self.talker = talk.Talker(
            self.sec, facts=lambda now: ['Teraz: piątek.'], week=lambda fam: self.week_pct if fam == 'opus' else None,
            run=run, clock=lambda: NOON, env=self.env, log=lambda s: None, tag='phone',
        )
        self.phone = phone.Phone(self.sec, self.talker.answer, log=lambda s: None, wise=self.wise, clock=lambda: self.now)
        self.server = phone.Server(('127.0.0.1', 0), self.phone)
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.token = phone.new_token(self.sec)
        self.stacja_token = phone.new_station_token(self.sec)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def http(self, path, doc=None, token=None):
        data = None if doc is None else json.dumps(doc).encode()
        req = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}{path}', data=data, headers={
            'Authorization': f'Bearer {self.token if token is None else token}'})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def remind(self, aid, at, text='Kawa'):
        self.wise.st['reminders'].append({'id': aid, 'text': text, 'at': at, 'set': NOON})
        self.wise.save()

    def test_the_phone_takes_the_reminders_and_gives_back_the_answers(self):
        self.remind('a', NOON + 60)
        self.remind('b', NOON + 30.7)
        self.remind('c', NOON + 90)
        code, got = self.http('/wise-one/waiting', {'rings': True})
        self.assertEqual((code, [(r['id'], r['at']) for r in got['reminders']]),
                         (200, [('b', int(NOON + 30.7)), ('a', int(NOON + 60)), ('c', int(NOON + 90))]))
        self.now = NOON + 100
        self.wise.st['reminders'][2]['at'] = NOON + 700  # c: put off on the desktop meanwhile, which stands
        self.wise.save()
        said = {'rings': True, 'answered': [{'id': 'a', 'at': int(NOON + 60)}, {'id': 'c', 'at': int(NOON + 90)},
                                            {'id': 'b', 'at': int(NOON + 30), 'again': int(NOON + 800)},
                                            {'id': 'x', 'at': 5}, {'id': 'b', 'at': 'zle'}, 'zle', {'id': 'c', 'at': 9, 'again': -1}]}
        for _ in range(2):  # the answer got lost and the phone says it again
            code, got = self.http('/wise-one/waiting', said)
            self.assertEqual((code, [(r['id'], r['at']) for r in got['reminders']]),
                             (200, [('c', int(NOON + 700)), ('b', int(NOON + 800))]))
        with open(self.wise.path, encoding='utf-8') as f:
            self.assertEqual({m['id'] for m in json.load(f)['reminders']}, {'b', 'c'})

    def test_an_answer_that_cannot_be_written_down_is_not_taken(self):
        self.remind('a', NOON + 60)
        with mock.patch.object(self.wise, 'save', return_value=False):
            code, got = self.http('/wise-one/waiting', {'answered': [{'id': 'a', 'at': NOON + 60}]})
        self.assertEqual((code, got['error']), (503, 'state'))
        self.assertEqual(len(self.http('/wise-one/waiting', {})[1]['reminders']), 1)

    def test_a_reminder_answered_on_the_phone_leaves_the_desktop(self):
        self.remind('a', NOON - 5)
        self.assertEqual(self.wise.step(NOON)['kind'], 'remind')
        self.http('/wise-one/waiting', {'rings': True, 'answered': [{'id': 'a', 'at': NOON - 5}]})
        q = self.wise.step(NOON + 1)
        self.assertTrue(q is None or q['kind'] != 'remind')

    def test_the_threads_that_wait(self):
        def item(tid, kind='question', ago=600):
            return {'id': tid, 'kind': kind, 'title': 'T ' + tid, 'project': 'Luneta', 'path': '', 'link': 'https://l/' + tid, 'run': 'r', 'at': NOON - ago}
        self.wise.feed(t3={'items': [item('1'), item('2', 'finished'), item('3', ago=60), item('4', 'failed'), item('5')], 'error': None})
        self.wise.hush('t3:5', 'r', NOON + 3600, put_off=True)
        self.assertEqual([(t['id'], t['kind'], t['link']) for t in self.http('/wise-one/waiting', {})[1]['threads']],
                         [('1', 'question', 'https://l/1'), ('4', 'failed', 'https://l/4')])
        self.wise.feed(t3={'items': [], 'error': 'T3 Code state: locked'})
        self.assertIsNone(self.http('/wise-one/waiting', {})[1]['threads'])

    def test_a_bubble_nobody_answered_does_not_hide_the_thread_from_the_phone(self):
        it = {'id': '1', 'kind': 'question', 'title': 'T', 'project': 'L', 'path': '', 'link': 'https://l', 'run': 'r', 'at': NOON - 600}
        self.wise.feed(t3={'items': [it], 'error': None})
        self.assertEqual(self.wise.step(NOON)['kind'], 't3')
        for m in range(5, 120, 5):
            self.wise.step(NOON + m * 60)
            self.now = NOON + m * 60
            self.assertEqual(len(self.http('/wise-one/waiting', {})[1]['threads']), 1, m)
        self.wise.hush('t3:1', 'r', 4102444800)  # opened from the bubble
        self.assertEqual(self.http('/wise-one/waiting', {})[1]['threads'], [])

    def test_who_may_ask_for_what_waits(self):
        code, got = self.http('/wise-one/waiting', {}, token=self.stacja_token)
        self.assertEqual((code, got['error']), (403, 'station_forbidden'))
        for bad in ([], {'rings': 'tak'}):
            self.assertEqual(self.http('/wise-one/waiting', bad)[0], 400)
        self.assertEqual(self.http('/wise-one/waiting')[0], 404)  # a GET
        self.phone.wise = None
        self.assertEqual(self.http('/wise-one/waiting', {})[1]['error'], 'no_home')  # not an empty list

    def test_where_a_reminder_will_be_seen_is_said_as_it_is(self):
        def said(at, token=None):
            self.reply_doc = {'text': 'Jasne.', 'mood': 'happy', 'home_actions': [{'kind': 'remind', 'text': 'Kawa', 'at': at}]}
            return self.http('/wise-one/talk', {'said': 'przypomnij'}, token=token)[1]['autoActions'][0]['message']
        both = 'na pulpicie i w telefonie'
        self.assertNotIn('telefon', said('+5m'))  # the phone never asked: it does not know of reminders
        self.http('/wise-one/waiting', {'rings': False})
        self.assertNotIn('telefon', said('+5m'))  # no leave to show notifications
        self.http('/wise-one/waiting', {'rings': True})
        self.assertIn(both, said('+5m'))  # asked for on the phone, which looks again right after
        self.assertNotIn('telefon', said('+5m', self.stacja_token))  # too soon for its next look
        self.assertIn(both, said('+1h', self.stacja_token))
        self.assertTrue(any('dzwoni z nimi sam' in f for f in talk.facts(self.wise, NOON, {})))
        for late, here, there in ((15, True, True), (50, False, True), (120, False, False)):
            now = NOON + late * 60
            self.assertEqual((self.wise.phone_rings(now, now + 22 * 60), self.wise.phone_rings(now, now + 300, there=True)),
                             (here, there), late)

    def test_the_examples_of_the_contract(self):
        q, a = example('phone-waiting'), example('phone-waiting-answer')
        self.assertEqual(len(phone._answers(q['answered'], q['answered'][0]['at'])), 2)
        self.wise.feed(t3={'items': [dict(a['threads'][0], path='', at=NOON - 999)], 'error': None})
        self.remind('a', NOON + 60)
        got = self.http('/wise-one/waiting', q)[1]
        self.assertEqual((set(got), set(got['reminders'][0]), set(got['threads'][0])),
                         (set(a), set(a['reminders'][0]), set(a['threads'][0])))

    def test_auto_actions_cap_of_two_and_undo_and_no_undo_for_genesis(self):
        # 3 auto-eligible actions: first 2 run immediately (light + genesis_note), 3rd (remind) waits for tap.
        self.reply_doc = {
            'text': 'Włączam światło, dopisuję notatkę i ustawiam przypomnienie.',
            'mood': 'happy',
            'home_actions': [
                {'kind': 'light', 'light': 'light.biurko', 'state': 'on', 'text': 'Biurko'},
                {'kind': 'genesis_note', 'project': 'wise-one', 'text': 'Test notatki'},
                {'kind': 'remind', 'text': 'Kawa', 'at': '+1h'},
            ],
        }
        code, got = self.http('/wise-one/talk', {'said': 'zrób trzy rzeczy'})
        self.assertEqual(code, 200)
        self.assertEqual(len(got['autoActions']), 2)
        self.assertEqual(len(got['homeActions']), 1)  # 3rd exceeded AUTO_MAX=2 -> staged
        light_act, gen_act = got['autoActions']
        self.assertTrue(light_act['ok'] and light_act['canUndo'])
        self.assertTrue(gen_act['ok'] and not gen_act['canUndo'])
        self.assertIn('nie da się cofnąć', gen_act['message'])
        self.assertEqual(self.lights_turned, [('light.biurko', True)])
        self.assertEqual(self.notes_added, [('wise-one', 'Test notatki')])
        # Undo light: turns it back off, and a second undo fails with 404.
        self.assertEqual(self.http('/wise-one/undo', {'id': light_act['id']})[0], 200)
        self.assertEqual(self.lights_turned[-1], ('light.biurko', False))
        self.assertEqual(self.http('/wise-one/undo', {'id': light_act['id']})[0], 404)
        # Genesis note cannot be undone.
        self.assertEqual(self.http('/wise-one/undo', {'id': gen_act['id']})[0], 404)

    def propose(self, *home_actions):
        self.reply_doc = {'text': 'Jasne.', 'mood': 'happy', 'home_actions': list(home_actions)}
        return self.http('/wise-one/talk', {'said': 'zrób to'})[1]

    def test_an_answer_that_came_too_late_does_nothing_on_its_own(self):
        self.takes = phone.CLIENT_WAIT + 1  # the phone has hung up: nobody would see it, or the way back
        got = self.propose({'kind': 'light', 'light': 'light.biurko', 'state': 'on'})
        self.assertEqual((got['autoActions'], [a['kind'] for a in got['homeActions']], self.lights_turned), ([], ['light'], []))

    def test_looking_things_up_first_is_part_of_the_wait(self):
        light = {'kind': 'light', 'light': 'light.biurko', 'state': 'on'}
        look, self.wise.lights.look_async = self.wise.lights.look_async, lambda: setattr(self, 'now', self.now + 40)
        self.takes = 50  # 40 + 50 s is before the phone hangs up, but the light may take longer than what is left
        self.assertEqual((self.propose(light)['autoActions'], self.lights_turned), ([], []))
        self.wise.lights.look_async = look
        self.assertEqual(len(self.propose(light)['autoActions']), 1)

    def test_what_failed_can_be_tapped_again_unless_it_may_have_happened(self):
        results = [{'error': 'HTTP 502'}, {'ok': True}]
        self.wise.thread_sender = lambda tid, msg: results.pop(0)
        aid = self.propose({'kind': 'thread_reply', 'thread': 'th-42', 'text': 'Dalej'})['homeActions'][0]['id']
        self.assertEqual([self.http('/wise-one/act', {'id': aid})[0] for _ in range(3)], [502, 200, 404])
        self.wise.thread_sender = lambda tid, msg: {'error': 'brak odpowiedzi w 30 s', 'unsure': True}
        aid = self.propose({'kind': 'thread_reply', 'thread': 'th-42', 'text': 'Dalej'})['homeActions'][0]['id']
        code, got = self.http('/wise-one/act', {'id': aid})
        self.assertIn('Mogła jednak dojść', got['message'])
        self.assertEqual((code, self.http('/wise-one/act', {'id': aid})[0]), (502, 404))

    def test_a_light_that_may_have_followed_can_be_tapped_again(self):
        self.sec['auto_actions'] = []
        results = [{'error': 'x', 'sent': True}, {'ok': True}]
        self.wise.lights.turn = lambda light, on: results.pop(0)
        light = self.wise.lights.items[0]['id']
        aid = self.propose({'kind': 'light', 'light': light, 'state': 'on', 'text': 'x'})['homeActions'][0]['id']
        self.assertEqual([self.http('/wise-one/act', {'id': aid})[0] for _ in range(3)], [502, 200, 404])

    def test_a_note_and_a_build_that_may_have_happened_are_not_done_twice(self):
        self.sec['auto_actions'] = []
        self.wise.genesis.add_note = lambda topic, text: {'error': 'TimeoutExpired: …', 'unsure': True}

        def rerun(full_name, run_id):
            raise TimeoutError('timed out')
        self.wise.build_rerunner = rerun
        for a, word in (({'kind': 'genesis_note', 'project': 'wise-one', 'text': 'x'}, 'mogła jednak'),
                        ({'kind': 'build_rerun', 'repo': 'afterlife', 'run_id': 99}, 'Mógł jednak')):
            aid = self.propose(a)['homeActions'][0]['id']
            code, got = self.http('/wise-one/act', {'id': aid})
            self.assertIn(word, got['message'])
            self.assertEqual((code, self.http('/wise-one/act', {'id': aid})[0]), (502, 404))

    def test_a_restart_that_did_not_work_may_be_done_again(self):
        self.reply_doc = {'text': 'a', 'mood': 'happy', 'home_actions': [{'kind': 'game_restart', 'server': 'mc'}]}
        servers = [{'key': 'mc', 'label': 'MC', 'canRestart': True}]

        def trail():
            return [d['what'] for d in self.wise.journal.tail()]
        aid = self.http('/wise-one/talk', {'said': 'x', 'gameServers': servers})[1]['homeActions'][0]['id']
        for result in ({'ok': False, 'message': 'brak sieci'}, {'ok': False, 'unsure': True}, {'ok': True}):
            self.assertEqual(self.http('/wise-one/act', {'id': aid, 'clientResult': result})[0], 200)
        self.assertEqual(trail(), ['proposed', 'yes', 'failed', 'yes', 'unknown', 'yes', 'done'])
        self.assertEqual(self.http('/wise-one/act', {'id': aid, 'clientResult': {'ok': True}})[0], 404)
        # tried in vain and left alone: the journal keeps the failure, not "nobody tapped"
        aid = self.http('/wise-one/talk', {'said': 'x', 'gameServers': servers})[1]['homeActions'][0]['id']
        self.http('/wise-one/act', {'id': aid, 'clientResult': {'ok': False}})
        self.now += phone.PENDING_TTL + 1
        self.propose()
        self.assertEqual((trail()[-1], self.phone.tried), ('failed', set()))

    def test_a_task_closed_or_added_here_is_known_at_once(self):
        new = self.propose({'kind': 'task', 'project': 'Inbox', 'text': 'Nowe'})['autoActions'][0]
        self.assertEqual(self.wise._tasks(), {55: 'Zrób zakupy', 101: 'Nowe'})
        self.http('/wise-one/undo', {'id': new['id']})
        aid = self.propose({'kind': 'task_close', 'task_id': 55})['homeActions'][0]['id']
        self.assertEqual(self.http('/wise-one/act', {'id': aid})[0], 200)
        self.assertEqual(self.wise._tasks(), {})
        # Vikunja looked at after that knows better: reopened there, and another one done there
        self.propose({'kind': 'task', 'project': 'Inbox', 'text': 'Inne'})
        self.wise.feed(vik={'due': [{'id': 55, 'title': 'Zrób zakupy'}], 'open': {}, 'at': NOON + 1, 'open_at': NOON + 1})
        self.assertEqual(self.wise._tasks(), {55: 'Zrób zakupy'})

    def test_a_failed_undo_can_be_tried_again(self):
        aid = self.propose({'kind': 'light', 'light': 'light.biurko', 'state': 'on'})['autoActions'][0]['id']
        turn, self.wise.lights.turn = self.wise.lights.turn, lambda light, on: {'error': 'HTTP 502'}
        self.assertEqual(self.http('/wise-one/undo', {'id': aid})[0], 502)
        self.wise.lights.turn = turn
        self.assertEqual([self.http('/wise-one/undo', {'id': aid})[0] for _ in range(2)], [200, 404])

    def test_two_orders_confirmed_in_one_second_are_two(self):
        got = self.propose(*({'kind': 'thread', 'repo': 'Luneta', 'text': t, 'at': '+2h'} for t in ('Pierwszy', 'Drugi')))
        for a in got['homeActions']:
            self.assertEqual(self.http('/wise-one/act', {'id': a['id']})[0], 200)
        self.assertEqual([s['title'] for s in self.wise.st['scheduled']], ['Pierwszy', 'Drugi'])

    def test_what_nobody_tapped_is_written_down_as_gone(self):
        self.propose({'kind': 'task_close', 'task_id': 55})
        self.assertIn('czeka na kliknięcie', '\n'.join(actions.lines(self.wise.journal, self.now)))
        self.now += phone.PENDING_TTL + 1
        self.propose()
        self.assertIn('przepadło', '\n'.join(actions.lines(self.wise.journal, self.now)))

    def test_a_thread_says_when_the_week_is_nearly_used_up(self):
        self.wise.limits = [{'label': 'week', 'pct': 95.0}]
        got = self.propose({'kind': 'thread', 'repo': 'Luneta', 'text': 'x'})
        self.assertIn('limit tygodnia jest zużyty w 95%', got['homeActions'][0]['summary'])

    def test_a_server_restart_without_its_result_is_not_used_up(self):
        self.reply_doc = {'text': 'a', 'mood': 'happy', 'home_actions': [{'kind': 'game_restart', 'server': 'mc'}]}
        _, got = self.http('/wise-one/talk', {'said': 'x', 'gameServers': [{'key': 'mc', 'label': 'MC', 'canRestart': True}]})
        aid = got['homeActions'][0]['id']
        self.assertEqual(self.http('/wise-one/act', {'id': aid})[0], 400)
        self.assertEqual(self.http('/wise-one/act', {'id': aid, 'clientResult': {'ok': True}})[0], 200)

    def test_every_quick_model_is_one_that_answers(self):
        self.sec['phone_models'] = ['claude-sonnet-5-6', 'claude-haiku-5-5']
        st = self.http('/wise-one/status')[1]
        self.assertEqual([m['id'] for m in st['quickModels']], ['claude-sonnet-5-6'])

    def test_no_speech_recognition_here_during_a_game(self):
        self.phone.transcriber = SimpleNamespace(available=lambda: True, transcribe=lambda *a, **k: self.fail('started'))
        self.wise.game = True
        with self.assertRaises(phone.Refused) as e:
            self.phone.transcribe(b'0' * 128)
        self.assertEqual(e.exception.word, 'stt_off')

    def test_auto_actions_empty_forces_confirmation_for_everything(self):
        self.sec['auto_actions'] = []
        self.reply_doc = {'text': 'Mogę zapalić.', 'mood': 'happy',
                          'home_actions': [{'kind': 'light', 'light': 'light.biurko', 'state': 'on', 'text': 'Biurko'}]}
        code, got = self.http('/wise-one/talk', {'said': 'zapal biurko'})
        self.assertEqual(code, 200)
        self.assertEqual(got['autoActions'], [])
        self.assertEqual(len(got['homeActions']), 1)
        self.assertEqual(self.lights_turned, [])

    def test_confirm_only_actions_double_tap_and_thread_model_override(self):
        self.reply_doc = {
            'text': 'Proponuję cztery akcje.',
            'mood': 'thinking',
            'home_actions': [
                {'kind': 'thread', 'repo': 'Luneta', 'text': 'Popraw kod', 'model': 'sonnet'},
                {'kind': 'thread_reply', 'thread': 'th-42', 'text': 'Kontynuuj'},
                {'kind': 'task_close', 'task_id': 55, 'text': 'Zrób zakupy'},
                {'kind': 'build_rerun', 'repo': 'afterlife', 'text': 'Ponów CI'},
            ],
        }
        code, got = self.http('/wise-one/talk', {'said': 'wszystkie akcje'})
        self.assertEqual(code, 200)
        self.assertEqual(got['autoActions'], [])
        by_kind = {a['kind']: a for a in got['homeActions']}
        self.assertEqual(set(by_kind), {'thread', 'thread_reply', 'task_close', 'build_rerun'})
        for kind in ('thread', 'thread_reply', 'build_rerun'):
            self.assertTrue(by_kind[kind]['requiresBiometric'], kind)
        self.assertNotIn('requiresBiometric', by_kind['task_close'])
        self.assertEqual([m['id'] for m in by_kind['thread']['models']], ['sonnet', 'opus', 'neon'])
        # Unknown thread model rejected with 400 and does NOT consume the action.
        self.assertEqual(self.http('/wise-one/act', {'id': by_kind['thread']['id'], 'model': 'gpt'})[0], 400)
        # Override thread model to opus; double tap gets 404 and runs only once.
        self.assertEqual(self.http('/wise-one/act', {'id': by_kind['thread']['id'], 'model': 'opus'})[0], 200)
        self.assertEqual(self.http('/wise-one/act', {'id': by_kind['thread']['id'], 'model': 'opus'})[0], 404)
        self.assertEqual(len(self.launched), 1)
        self.assertEqual(self.launched[0][1], 'claude-opus-5-6')
        # Execute thread_reply, task_close, build_rerun.
        self.assertEqual(self.http('/wise-one/act', {'id': by_kind['thread_reply']['id']})[0], 200)
        self.assertEqual(self.sent_threads, [('th-42', 'Kontynuuj')])
        self.assertEqual(self.http('/wise-one/act', {'id': by_kind['task_close']['id']})[0], 200)
        self.assertEqual(self.closed_tasks, [(55, True)])
        self.assertEqual(self.http('/wise-one/act', {'id': by_kind['build_rerun']['id']})[0], 200)
        self.assertEqual(self.rerun_builds, [('ariku/afterlife', 99)])

    def test_a_station_neither_starts_a_thread_nor_writes_to_one(self):
        st = self.http('/wise-one/status', token=self.stacja_token)[1]
        self.assertFalse({'thread', 'thread_reply'} & set(st['homeActions']))
        asked = ({'kind': 'thread', 'repo': 'Luneta', 'text': 'Popraw kod'},
                 {'kind': 'thread_reply', 'thread': 'th-42', 'text': 'Dalej'})
        self.reply_doc = {'text': 'a', 'mood': 'neutral', 'home_actions': list(asked)}
        self.assertEqual(self.http('/wise-one/talk', {'said': 'x'}, token=self.stacja_token)[1]['homeActions'], [])
        # offered to the phone, tapped by the station: refused, and the phone can still do it
        for a in asked:
            aid = self.propose(a)['homeActions'][0]['id']
            code, got = self.http('/wise-one/act', {'id': aid}, token=self.stacja_token)
            self.assertEqual((code, got['error']), (403, 'station_forbidden'))
            self.assertEqual((self.launched, self.sent_threads), ([], []) if a['kind'] == 'thread' else (self.launched, []))
            self.assertEqual(self.http('/wise-one/act', {'id': aid})[0], 200)
        self.assertEqual((len(self.launched), len(self.sent_threads)), (1, 1))

    def test_unknown_targets_are_refused(self):
        self.reply_doc = {
            'text': 'Próbuję.',
            'mood': 'neutral',
            'home_actions': [
                {'kind': 'thread_reply', 'thread': 'th-unknown', 'text': 'Hej'},
                {'kind': 'task_close', 'task_id': 9999, 'text': 'Nieznane'},
                {'kind': 'build_rerun', 'repo': 'nieznane', 'text': 'CI'},
                {'kind': 'game_restart', 'server': 'enshrouded', 'text': 'Enshrouded'},
            ],
        }
        whole = self.reply_doc
        self.reply_doc = dict(whole, home_actions=[{'kind': ['light']}, {'kind': {'a': 1}}])  # not what was asked for, and no reason to fall over
        code, got = self.http('/wise-one/talk', {'said': 'x'})
        self.assertEqual((code, got['text'], got['autoActions']), (200, 'Próbuję.', []))
        self.reply_doc = whole
        code, got = self.http('/wise-one/talk', {
            'said': 'zrób coś dziwnego',
            'gameServers': [{'key': 'minecraft', 'label': 'Minecraft', 'canRestart': True},
                            {'key': 'enshrouded', 'label': 'Enshrouded', 'canRestart': False}],
        })
        self.assertEqual(code, 200)
        self.assertEqual(got['homeActions'], [])
        self.assertEqual([(a['kind'], a['ok'], a['canUndo']) for a in got['autoActions']],
                         [(k, False, False) for k in ('thread_reply', 'task_close', 'build_rerun', 'game_restart')])
        self.assertEqual(got['autoActions'][0]['message'], 'Tego nie zrobię: nie znam wątku T3 „th-unknown”.')

    def test_station_token_blocks_restarts_builds_and_transcribe(self):
        code, st = self.http('/wise-one/status', token=self.stacja_token)
        self.assertEqual(code, 200)
        self.assertEqual(st['role'], 'stacja')
        self.assertFalse(st['stt'])
        self.assertNotIn('build_rerun', st['homeActions'])
        self.assertNotIn('game_restart', st['homeActions'])
        # Stage a build_rerun and game_restart from the main phone, then try to trigger them with station token -> 403!
        self.reply_doc = {
            'text': 'Proponuję.',
            'mood': 'neutral',
            'home_actions': [
                {'kind': 'build_rerun', 'repo': 'afterlife', 'text': 'Afterlife'},
                {'kind': 'game_restart', 'server': 'minecraft', 'text': 'Minecraft'},
            ],
        }
        _, got = self.http('/wise-one/talk', {
            'said': 'restart i build',
            'gameServers': [{'key': 'minecraft', 'label': 'Minecraft', 'canRestart': True}],
        })
        by_kind = {a['kind']: a for a in got['homeActions']}
        self.assertTrue(by_kind['game_restart']['clientSide'])
        self.assertTrue(by_kind['game_restart']['requiresBiometric'])
        self.assertEqual(self.http('/wise-one/act', {'id': by_kind['build_rerun']['id']}, token=self.stacja_token)[0], 403)
        self.assertEqual(self.http('/wise-one/act', {'id': by_kind['game_restart']['id']}, token=self.stacja_token)[0], 403)
        self.assertEqual(self.rerun_builds, [])
        # Main phone can still report game_restart clientResult and log it.
        code, res = self.http('/wise-one/act', {'id': by_kind['game_restart']['id'], 'clientResult': {'ok': True, 'message': 'Restart ruszył.'}})
        self.assertEqual((code, res['ok']), (200, True))
        # Transcribe refused for station.
        req = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}/wise-one/transcribe',
                                     data=b'0' * 128, headers={'Authorization': f'Bearer {self.stacja_token}'})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 403)
        e.exception.close()

    def test_fallback_reports_replaced_note(self):
        self.week_pct = 95.0
        code, got = self.http('/wise-one/talk', {'said': 'hej', 'model': 'claude-opus-5-6'})
        self.assertEqual(code, 200)
        self.assertEqual(got['model'], 'claude-haiku-5-5')
        self.assertEqual(got['requestedModel'], 'claude-opus-5-6')
        self.assertEqual(got['replacedNote'], 'zamiast Opusa')


if __name__ == '__main__':
    unittest.main()
