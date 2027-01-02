import http.server
import io
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from types import SimpleNamespace

from piwnica_dashboard import voice

SECOND = b'\1\0' * 1000  # at 1000 samples a second


class Pipe:
    def __init__(self):
        self.got, self.broken = b'', False

    def write(self, data):
        if self.broken:
            raise BrokenPipeError
        self.got += data

    def flush(self):
        pass

    close = flush


class Proc:
    def __init__(self, cmd):
        self.cmd, self.returncode, self.ended, self.stdin = cmd, None, 0, Pipe()

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode, self.ended = -15, self.ended + 1

    def wait(self, timeout=None):
        return self.returncode


class TestWords(unittest.TestCase):
    def test_what_cannot_be_read_aloud_is_left_out(self):
        self.assertEqual(voice.speakable('**Zadanie** #1382 w „companion_app” 😈 robi `Opus 5.6`'),
                         'Zadanie numer 1382 w companion app  robi Opus 5 6')
        self.assertEqual(voice.speakable('Patrz [tutaj](https://a.example/x) albo https://b.example/y'), 'Patrz tutaj albo link')
        self.assertEqual(voice.speakable('Jasne — o 18:30, 57%.'), 'Jasne, o 18:30, 57%.')
        self.assertEqual(voice.speakable('26.12.2026'), '26.12.2026')
        self.assertEqual(voice.speakable('Miłej drogi. :3 Wynik 2:3, o 12:30.'), 'Miłej drogi.  Wynik 2:3, o 12:30.')

    def test_sentences(self):
        self.assertEqual(voice.sentences('Hej. Wątek skończył pracę! Zerkniesz?\n- pierwsze\n\n…'),
                         ['Hej. Wątek skończył pracę!', 'Zerkniesz? pierwsze.'])
        self.assertEqual(voice.sentences('😈'), [])
        self.assertEqual(voice.sentences(None), [])


class TestVoice(unittest.TestCase):
    def setUp(self):
        self.t, self.up, self.asked, self.procs, self.logged, self.on = 1000.0, True, [], [], [], True
        self.seconds, self.broken, self.guard, self.guarded = 3, None, 0, []

    def voice(self, **sec):
        def speech(url, body, rate=0):
            self.asked.append(body['input'])
            if self.broken:
                raise self.broken
            yield 1000
            for _ in range(self.seconds):
                yield SECOND

        def popen(cmd, **kw):
            self.procs.append(Proc(cmd))
            return self.procs[-1]

        def sleep(s):
            self.t += s

        def run(cmd, **kw):
            self.guarded.append(cmd)
            self.assertEqual(kw['timeout'], voice.GUARD_WAIT)  # a guard that hangs must not hold her up
            if isinstance(self.guard, Exception):
                raise self.guard
            return SimpleNamespace(returncode=self.guard)
        return voice.Voice(dict({'voice_url': 'http://127.0.0.1:1', 'quiet_hours': []}, **sec), on=lambda: self.on,
                           log=self.logged.append, speech=speech, alive=lambda url: self.up, popen=popen, which=lambda n: '/usr/bin/' + n,
                           clock=lambda: self.t, sleep=sleep, run=run)

    def run_jobs(self, v):
        while not v.jobs.empty():
            v.make(v.jobs.get())

    def test_sentence_by_sentence(self):
        v = self.voice(voice_volume=0.5)
        v.say('To jest pierwsze zdanie. To jest drugie zdanie.')
        self.run_jobs(v)
        self.assertEqual((self.asked, v.clips.qsize()), (['To jest pierwsze zdanie.', 'To jest drugie zdanie.'], 2))
        v.play(v.clips.get())
        p = self.procs[0]
        self.assertEqual((p.cmd[0], '--rate=1000' in p.cmd, '--volume=32768' in p.cmd), ('/usr/bin/paplay', True, True))
        self.assertEqual((p.stdin.got, v.playing), (SECOND * 3, None))

    def test_a_sentence_starts_before_all_of_it_is_there(self):
        v, seen = self.voice(), []

        def speech(url, body, rate=0):
            yield 1000
            for _ in range(5):
                seen.append(v.clips.qsize())
                yield SECOND
        v.speech = speech
        v.say('x' * 80 + '.')  # about 7 s of speech: it starts with 2.4 s of it there
        self.run_jobs(v)
        self.assertEqual((seen, v.clips.qsize()), ([0, 0, 0, 1, 1], 1))

    def test_a_slower_server_gets_a_longer_lead(self):
        v = self.voice()

        def speech(url, body, rate=0):
            yield 1000
            for _ in range(4):
                self.t += 2  # two seconds of work for a second of speech
                seen.append(v.clips.qsize())
                yield SECOND * 1
        v.speech, seen = speech, []
        v.say('x' * 43 + '.')  # about 4 s
        self.run_jobs(v)
        self.assertEqual((v.pace, seen), (2.0, [0, 0, 1, 1]))
        seen.clear()
        v.clips.get()
        v.say('x' * 43 + '.')
        self.run_jobs(v)
        self.assertEqual(seen, [0, 0, 0, 1])

    def test_hush_stops_what_plays_and_drops_the_rest(self):
        v = self.voice()
        v.say('To jest pierwsze zdanie. To jest drugie zdanie.')
        v.make(v.jobs.get())
        v.playing = playing = Proc(['paplay'])
        v.hush()
        self.assertEqual(playing.ended, 1)
        self.run_jobs(v)
        self.assertEqual(self.asked, ['To jest pierwsze zdanie.'])
        v.play(v.clips.get())
        self.assertEqual(self.procs, [])

    def test_switched_off_or_in_quiet_hours_nothing_is_asked(self):
        v = self.voice()
        self.on = False
        v.wake()
        v.say('Halo, halo, słychać mnie?')
        self.assertTrue(v.jobs.empty())
        self.on = True
        v.say('Halo, halo, słychać mnie?')
        self.on = False  # a game has started in between
        self.run_jobs(v)
        self.assertEqual(self.asked, [])
        self.on = True
        v = self.voice(quiet_hours=[0, 24])
        v.allowed() or v.say('Halo, halo, słychać mnie?')
        self.assertTrue(v.jobs.empty())

    def test_the_server_starts_when_the_owner_writes_and_stops_when_idle_or_in_a_game(self):
        self.up = False
        v = self.voice(voice_command=['~/glos.sh'], voice_idle_min=10)
        start = v.popen
        v.popen = lambda cmd, **kw: (setattr(self, 'up', True), start(cmd, **kw))[1]
        v.wake()
        self.run_jobs(v)
        self.assertEqual([p.cmd for p in self.procs], [[os.path.expanduser('~/glos.sh')]])
        self.assertEqual((len(self.asked), v.clips.qsize()), (1, 0))  # warmed up, not heard
        v.wake()
        self.run_jobs(v)
        self.assertEqual(len(self.asked), 1)  # warm already
        self.t += 9 * 60
        v.make(None)
        self.assertEqual(self.procs[0].ended, 0)
        self.t += 2 * 60
        v.make(None)
        self.assertEqual((self.procs[0].ended, v.server), (1, None))
        self.up = False
        v.wake()
        self.run_jobs(v)
        v.release()
        self.run_jobs(v)
        self.assertEqual((len(self.procs), self.procs[1].ended), (2, 1))

    def guarded_voice(self):
        self.up = False
        v = self.voice(voice_command=['glos'], voice_guard=['~/straznik', '--cicho'])
        start = v.popen
        v.popen = lambda cmd, **kw: (setattr(self, 'up', True), start(cmd, **kw))[1]
        return v

    def say(self, v):
        v.say('To jest pierwsze zdanie. To jest drugie zdanie.')
        self.run_jobs(v)

    def test_a_busy_graphics_card_leaves_her_without_a_voice_until_it_is_free(self):
        v, self.guard = self.guarded_voice(), 2
        v.wake()
        self.run_jobs(v)
        self.say(v)
        self.assertEqual((self.procs, self.asked, v.clips.qsize()), ([], [], 0))
        self.assertEqual(self.guarded, [[os.path.expanduser('~/straznik'), '--cicho']] * 2)  # not for every sentence
        self.assertEqual((len(self.logged), v.error), (1, None))  # no trouble, and told once
        self.guard = 0
        self.say(v)
        self.assertEqual(([p.cmd for p in self.procs], len(self.asked)), ([['glos']], 2))
        self.say(v)
        self.assertEqual(len(self.guarded), 3)  # her own server runs: nobody is asked

    def test_a_guard_that_cannot_tell_is_a_no_and_it_is_said(self):
        for guard, why in ((subprocess.TimeoutExpired('x', 10), 'did not answer in 10 s'), (FileNotFoundError('straznik'), 'straznik'),
                           (1, 'ended with 1')):
            v, self.guard = self.guarded_voice(), guard
            self.say(v)
            self.assertIn(why, v.error)
            self.assertEqual(self.procs, [])
        self.guard = 2
        self.say(v)
        self.assertIsNone(v.error)

    def test_a_game_that_starts_while_the_guard_is_asked(self):
        v = self.guarded_voice()
        ask = v.run
        v.run = lambda cmd, **kw: (setattr(self, 'on', False), ask(cmd, **kw))[1]
        self.say(v)
        self.assertEqual((len(self.guarded), self.procs), (1, []))

    def test_a_real_command_as_the_guard(self):
        v = self.voice(voice_command=['glos'])
        v.run = subprocess.run
        for code in (2, 0):
            v.sec['voice_guard'], v.refused = [sys.executable, '-c', f'raise SystemExit({code})'], None
            self.assertIs(v._card_free(), code == 0)

    def test_trouble_is_said_once_and_goes_with_the_next_success(self):
        self.up = False
        v = self.voice()
        for _ in range(2):
            v.say('Halo, halo, słychać mnie?')
            self.run_jobs(v)
        self.assertEqual(len(self.logged), 1)
        self.assertIn('no speech server', v.error)
        self.up, self.broken = True, ValueError('the speech server answered 500')
        v.say('Halo, halo, słychać mnie?')
        with self.assertRaises(ValueError):  # _make_all() writes it down
            self.run_jobs(v)
        self.assertTrue(v.clips.empty())
        self.broken = None
        v.say('Halo, halo, słychać mnie?')
        self.run_jobs(v)
        self.assertIsNone(v.error)

    def test_a_server_that_dies_or_never_answers(self):
        self.up = False
        v = self.voice(voice_command=['x'])
        v.say('Halo, halo, słychać mnie?')
        self.run_jobs(v)
        self.assertIn('did not answer', v.error)
        self.assertEqual((self.procs[0].ended, v.server), (1, None))
        start = v.popen
        v.popen = lambda cmd, **kw: (start(cmd, **kw), setattr(self.procs[-1], 'returncode', 1), self.procs[-1])[2]
        v.say('Halo, halo, słychać mnie?')
        self.run_jobs(v)
        self.assertIn('ended before', v.error)

    def test_off_without_an_address(self):
        self.assertIsNone(voice.Voice.from_config({'voice': True, 'voice_url': ''}, lambda: True))

    def test_a_player_that_ends_by_itself_is_trouble_a_hushed_one_is_not(self):
        v = self.voice()
        start = v.popen

        def popen(cmd, **kw):
            p = start(cmd, **kw)
            p.stdin.broken, p.returncode = True, 1
            return p
        v.popen = popen
        v.say('Halo, halo, słychać mnie?')
        self.run_jobs(v)
        v.play(v.clips.get())
        self.assertIn('paplay ended with 1', v.error)

    def test_another_speaker_and_this_one_when_it_is_off(self):
        v = self.voice(voice_player=['ssh', 'speaker', 'aplay -r {rate} -v {volume}'], voice_volume=0.5)
        start, off = v.popen, True

        def popen(cmd, **kw):
            p = start(cmd, **kw)
            if off and cmd[0] == 'ssh':
                p.returncode = 3
            return p
        v.popen = popen

        def say():
            self.procs.clear()
            v.say('Halo, halo, słychać mnie?')
            self.run_jobs(v)
            v.play(v.clips.get())
            return [os.path.basename(p.cmd[0]) for p in self.procs]
        self.assertEqual(say(), ['ssh', 'paplay'])
        self.assertEqual(self.procs[0].cmd, ['ssh', 'speaker', 'aplay -r 1000 -v 50'])
        self.assertEqual(self.procs[1].stdin.got, SECOND * 3)  # the whole sentence, not what was left of it
        self.assertEqual(say(), ['paplay'])  # not asked again at once
        self.t += 61
        self.assertEqual(say(), ['ssh', 'paplay'])
        self.assertEqual((len(self.logged), v.error), (1, None))  # a speaker that is off is no trouble
        self.t += 61
        off = False
        self.assertEqual(say(), ['ssh'])
        self.assertEqual(self.procs[0].stdin.got, SECOND * 3)

    def test_the_other_speaker_connects_while_she_thinks(self):
        v = self.voice(voice_player=['ssh', 'play'], voice_player_wake=['ssh', 'connect'])
        asked, code = [], 3

        def run(cmd, **kw):
            asked.append(cmd)
            return SimpleNamespace(returncode=code)
        v.run, start = run, v.popen

        def popen(cmd, **kw):
            p = start(cmd, **kw)
            p.wait = lambda timeout=None: 0
            return p
        v.popen = popen

        def say():
            self.procs.clear()
            v.say('Halo, halo, słychać mnie?')
            self.run_jobs(v)
            v.play(v.clips.get())
            return [os.path.basename(p.cmd[0]) for p in self.procs]
        v.wake()
        v.waking.join()
        self.t += voice.FAR_WAKE + 1  # she thought for long
        self.assertEqual(say(), ['paplay'])  # off: no second try of a speaker just known to be missing
        self.assertEqual(asked, [['ssh', 'connect']])  # one question for the key and the answer
        self.assertEqual(len(self.logged), 1)
        code = 0
        self.t += voice.FAR_WAKE + 1  # switched on meanwhile, long before FAR_AGAIN is over
        v.wake()
        self.assertEqual(say(), ['ssh'])
        self.assertEqual(self.procs[0].stdin.got, SECOND * 3)
        self.assertEqual((len(asked), len(self.logged), v.error), (2, 2, None))

    def test_a_connecting_speaker_is_waited_for(self):
        v = self.voice(voice_player=['ssh', 'play'], voice_player_wake=['ssh', 'connect'])
        v.here_until, there = self.t + 60, threading.Event()

        def run(cmd, **kw):
            there.wait(5)
            return SimpleNamespace(returncode=0)
        v.run = run
        v.wake()
        v.say('Halo, halo, słychać mnie?')
        self.run_jobs(v)
        threading.Timer(0.1, there.set).start()
        v.play(v.clips.get())
        self.assertEqual([os.path.basename(p.cmd[0]) for p in self.procs], ['ssh'])

    def test_a_player_that_cannot_start_and_one_that_dies_half_way(self):
        v = self.voice(voice_player=['nope'])
        start = v.popen

        def popen(cmd, **kw):
            if cmd[0] == 'nope':
                raise FileNotFoundError('nope')
            return start(cmd, **kw)
        v.popen = popen
        v.say('Halo, halo, słychać mnie?')
        self.run_jobs(v)
        v.play(v.clips.get())
        self.assertEqual(self.procs[0].stdin.got, SECOND * 3)

        def dies(cmd, **kw):
            p = start(cmd, **kw)
            if cmd[0] == 'nope':
                write = p.stdin.write
                p.stdin.write = lambda d: (write(d), setattr(p, 'returncode', 1), setattr(p.stdin, 'broken', True))
            return p
        v.popen = dies
        self.t += 61
        self.procs.clear()
        v.say('Halo, halo, słychać mnie?')
        self.run_jobs(v)
        v.play(v.clips.get())
        self.assertEqual([p.stdin.got for p in self.procs], [SECOND, SECOND * 3])

    def test_player(self):
        self.assertIn('--volume=65536', voice.player(24000, 2, lambda n: n if n == 'pacat' else None))
        self.assertIsNone(voice.player(24000, 1, lambda n: None))


class TestServer(unittest.TestCase):
    """A real server on a Unix socket, answering with PCM, a WAV or an error."""

    def ask(self, data, headers=(), code=200, **kw):
        got = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append((self.path, self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(code)
                for h in headers:
                    self.send_header(*h)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                got.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

            def address_string(self):
                return ''
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's')
            self.assertFalse(voice.alive(f'unix:{path}'))
            with socketserver.UnixStreamServer(path, Handler) as srv:
                threading.Thread(target=lambda: (srv.handle_request(), srv.handle_request()), daemon=True).start()
                self.assertTrue(voice.alive(f'unix:{path}'))
                out = list(voice.speech(f'unix:{path}', {'input': 'hej'}, timeout=5, **kw))
        self.assertEqual(got, ['/health', ('/v1/audio/speech', b'{"input": "hej"}')])
        return out[0], b''.join(out[1:])

    def test_pcm(self):
        self.assertEqual(self.ask(b'\1\2\3\4', [('X-Audio-Sample-Rate', '48000')]), (48000, b'\1\2\3\4'))
        self.assertEqual(self.ask(b'\1\2'), (24000, b'\1\2'))
        self.assertEqual(self.ask(b'\1\2', rate=48000), (48000, b'\1\2'))

    def test_a_wav_loses_its_header(self):
        out = io.BytesIO()
        with wave.open(out, 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(22050)
            w.writeframes(b'\5\6' * 50000)
        self.assertEqual(self.ask(out.getvalue()), (22050, b'\5\6' * 50000))

    def test_an_error(self):
        with self.assertRaisesRegex(ValueError, 'answered 500'):
            self.ask(b'{}', code=500)


if __name__ == '__main__':
    unittest.main()
