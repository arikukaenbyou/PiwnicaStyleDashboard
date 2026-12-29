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
from piwnica_dashboard import phone, talk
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
        self.assertNotIn('dymku', call.system)  # the desktop's rules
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
        self.assertIn('dymku', self.calls[-1].system)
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
        cfg, runs = {'wise_one': dict(self.sec, phone_listen='192.0.2.7')}, []

        def go(new):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch('shutil.which', return_value='/usr/bin/qrencode'), \
                    mock.patch('subprocess.run', side_effect=lambda cmd, **kw: runs.append((cmd, kw['input'].decode()))):
                self.assertEqual(cli.cmd_phone(SimpleNamespace(new=new), cfg), 0)
            return out.getvalue()
        said = go(False)
        self.assertIn(self.token, runs[0][1])
        self.assertNotIn(self.token, said + ' '.join(runs[0][0]))
        self.assertIn('http://192.0.2.7:8791', said)
        go(True)
        self.assertNotEqual(phone.read_token(self.sec), self.token)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.cmd_phone(SimpleNamespace(new=False), {'wise_one': {}}), 1)


if __name__ == '__main__':
    unittest.main()
