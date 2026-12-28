"""Tests for collect/genesis.py, genesis_note action, cross-provider fallback, and phone homeActions/STT."""
import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace

from piwnica_dashboard import actions, phone, stt, talk, wise_one
from piwnica_dashboard.collect import genesis


class Done:
    def __init__(self, stdout='', returncode=0, stderr=''):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


class TestGenesisCollector(unittest.TestCase):
    def test_parses_status_topics_and_mentions(self):
        st = ('Sesje (2):\n'
              '  abc123 (#1590 rpg-lab) · pracuje · ariku-pc · rpg-lab · gałąź main\n'
              '  def456 (#1581 pz) · bezczynna · felix-pc · t3-1 · gałąź feat/a\n')
        tp = ('rpg-lab  (14)  2026-12-28T01:26:50Z  PR #20 i #21 w CI.\n'
              'wise-one-asystentka  (25)  2026-12-28T01:27:13Z  PR #25 scalony.\n')
        sh = '2026-12-28T01:00:00Z  Stary wpis.\n2026-12-28T01:26:50Z  Nowy wpis.\n'
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd[1:])
            if cmd[1:] == ['status']:
                return Done(st)
            if cmd[1:] == ['topic', 'list']:
                return Done(tp)
            if cmd[1:] == ['topic', 'show', 'rpg-lab']:
                return Done(sh)
            if cmd[1:3] == ['topic', 'note']:
                return Done('zapisane: rpg-lab\n')
            return Done('', 1, 'unknown')

        t = [1000.0]
        g = genesis.Genesis(exe='genesis', run=fake_run, clock=lambda: t[0])
        g._bin = lambda: '/usr/bin/genesis'
        lines = genesis.facts(g, 'Co słychać w rpg-lab?')
        text = '\n'.join(lines)
        self.assertIn('#1590 rpg-lab', text)
        self.assertIn('wise-one-asystentka', text)
        self.assertIn('Nowy wpis.', text)
        # Cached within 60 s
        genesis.facts(g, 'Co słychać w rpg-lab?')
        self.assertEqual(len(calls), 3)
        # Confirmed write invalidates cache
        res = g.add_note('rpg-lab', 'Decyzja z telefonu.')
        self.assertTrue(res['ok'])
        self.assertEqual(g.add_note('../bad', 'x')['error'], 'nieprawidłowa nazwa wątku Genesis')


class TestPhoneHomeActionsAndStt(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-phone-center-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.notes = []

        class FakeGen:
            def topic_names(self):
                return ['rpg-lab', 'wise-one-asystentka']

            def snapshot(self):
                return {'sessions': [], 'topics': [{'topic': 'rpg-lab', 'summary': 'ok'}], 'error': None}

            def add_note(s, topic, text):
                self.notes.append((topic, text))
                return {'ok': True, 'topic': topic}

        self.wise = wise_one.WiseOne(
            {'talk_actions': ['remind', 'task', 'thread', 'light', 'genesis_note']},
            path=os.path.join(self.dir, 'wise-one.json'), log=lambda s: None,
            spawn=lambda fn: fn(), front=lambda: None, gen=FakeGen(),
        )
        self.sec = {'phone_token_file': os.path.join(self.dir, 'phone.token')}
        phone.new_token(self.sec)

    def test_phone_stages_and_executes_home_action_once(self):
        def fake_answer(said, place=None):
            return {
                'text': 'Dopisać do Genesis?', 'mood': 'happy', 'actions': [], 'note': None,
                'model': 'gemini-4-neon-low', 'ms': 1200,
                'home_actions': [{'kind': 'genesis_note', 'project': 'rpg-lab', 'text': 'Sprawdzić PR #20 rano'}],
            }

        p = phone.Phone(self.sec, fake_answer, log=lambda s: None, wise=self.wise, clock=lambda: 1700000000.0)
        st = p.status()
        self.assertIn('gemini-4-neon-low', [m['id'] for m in st['models']])
        self.assertIn('genesis_note', st['homeActions'])
        r = p.talk({'said': 'dopisz w genesis do rpg-lab żeby sprawdzić PR 20 rano', 'model': 'gemini-4-neon-low'})
        self.assertEqual(len(r['homeActions']), 1)
        aid = r['homeActions'][0]['id']
        self.assertEqual(self.notes, [])  # nothing executed before tap!

        act_res = p.act({'id': aid})
        self.assertTrue(act_res['ok'])
        self.assertEqual(self.notes, [('rpg-lab', 'Sprawdzić PR #20 rano')])
        # One-time use: second tap is rejected
        with self.assertRaises(phone.Refused) as ctx:
            p.act({'id': aid})
        self.assertEqual(ctx.exception.code, 404)

    def test_phone_transcribe_uses_local_stt(self):
        fake_stt = SimpleNamespace(
            available=lambda: True,
            transcribe=lambda data, suffix='.wav': {'text': 'Zgaś światło w kuchni', 'ms': 420},
            release=lambda: None, close=lambda: None,
        )
        p = phone.Phone(self.sec, lambda s, place=None: None, log=lambda s: None, transcriber=fake_stt)
        self.assertTrue(p.status()['stt'])
        got = p.transcribe(b'RIFF' + b'\x00' * 200, 'audio/wav')
        self.assertEqual(got, {'ok': True, 'text': 'Zgaś światło w kuchni', 'ms': 420})

    def test_cross_provider_fallback_when_primary_fails(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd[0])
            if 'agy' in cmd[0]:
                return Done('', 1, 'quota exceeded')
            return Done(json.dumps({'subtype': 'success', 'structured_output': {'text': 'Jestem na zapasie.', 'mood': 'happy'}}))

        t = talk.Talker(
            {'talk_model': 'gemini-4-neon-low', 'talk_fallback': 'claude-sonnet-5-6', 'agy': '/bin/agy', 'claude': '/bin/claude'},
            memory=talk.Memory(os.path.join(self.dir, 'log.jsonl'), os.path.join(self.dir, 'mem.json')),
            run=fake_run, log=lambda s: None, env={'XDG_RUNTIME_DIR': self.dir},
        )
        r = t.answer('hej', now=1700000000.0)
        self.assertEqual(r['text'], 'Jestem na zapasie.')
        self.assertEqual(r['model'], 'claude-sonnet-5-6')
        self.assertEqual(len(calls), 2)

    def test_neon_thread_action_builds_antigravity_command(self):
        a, why = actions.check({'kind': 'thread', 'repo': 'Piwnica', 'text': 'Test', 'model': 'neon'},
                               1700000000.0, repos={'Piwnica': '/tmp/p'})
        self.assertIsNone(why)
        self.assertEqual(a['model'], 'neon')
        cmd = wise_one.start_command('t3', {'id': 'polecenie-1', 'title': 'Test', 'path': '/tmp/p', 'order': 'Zrób'},
                                     wise_one.DEFAULT_MODELS['neon'], 'origin/main')
        self.assertIn('antigravity', cmd)
        self.assertIn('gemini-4-neon', cmd)
        self.assertIn('thought_level=high', cmd)

    def test_transcriber_rejects_empty_audio(self):
        tr = stt.Transcriber({'stt': False})
        self.assertFalse(tr.available())
        self.assertIn('error', tr.transcribe(b''))


if __name__ == '__main__':
    unittest.main()
