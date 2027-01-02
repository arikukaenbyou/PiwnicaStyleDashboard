"""mic.py: what is said while the key is held. No microphone: a small program stands in for parec."""
import io
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest
import wave
from unittest import mock

import numpy as np

from piwnica_dashboard import mic

HEAD = f'#!{sys.executable}\nimport math, struct, sys, time\n'
TONE = ('def s(v, n=1600):\n    sys.stdout.buffer.write(b"".join(struct.pack("<h", int(v * math.sin(i / 3))) for i in range(n)))\n'
        '    sys.stdout.buffer.flush()\n    time.sleep(0.02)\n')
TALKS = HEAD + TONE + 'while True:\n    s(8000)\n    s(40)\n'
STOPS = HEAD + TONE + 'for _ in range(5):\n    s(8000)\n    s(40)\nwhile True:\n    s(40)\n'
MUTED = HEAD + TONE + 'while True:\n    s(0)\n'
DEAD = HEAD + 'sys.exit(1)\n'
STUCK = HEAD + 'time.sleep(60)\n'


def tone(level, seconds):
    n = int(mic.RATE * seconds)
    return (level * np.sin(np.arange(n) / 3)).astype('<i2').tobytes()


class FakeStt:
    def __init__(self, **answer):
        self.answer, self.woken, self.clips, self.wait = answer, 0, [], None

    def wake(self):
        self.woken += 1

    def transcribe(self, data):
        self.clips.append(data)
        if self.wait:
            self.wait.wait(5)
        return self.answer


class FakeWatch:
    error = None

    def __init__(self, press, release, cancel, log=None):
        self.wanted, self.closed = [], False

    def want(self, key):
        self.wanted.append(key)

    def close(self):
        self.closed = True


class TestSilence(unittest.TestCase):
    def quiet_after(self, *parts):
        s = mic.Silence()
        for p in parts:
            s.feed(p)
        return round(s.quiet, 1), s.spoke

    def test_it_counts_from_the_end_of_the_speech_however_loud_the_microphone_is(self):
        word = lambda v: tone(v, 0.3) + tone(v / 50, 0.1)  # noqa: E731
        for v in (1000, 20000):
            self.assertEqual(self.quiet_after(word(v) * 4, tone(v / 50, 2)), (2.1, True))
        self.assertLess(self.quiet_after(word(5000) * 10)[0], 0.3)

    def test_a_click_of_the_key_does_not_make_the_speech_after_it_silence(self):
        speech = (tone(900, 0.3) + tone(60, 0.1)) * 10
        self.assertLess(self.quiet_after(tone(60, 0.3), tone(30000, 0.1), speech)[0], 0.3)

    def test_a_fan_is_no_speech_and_odd_pieces_are_fine(self):
        s, fan = mic.Silence(), tone(500, 1)
        for i in range(0, len(fan), 777):
            s.feed(fan[i:i + 777])
        self.assertEqual((round(s.quiet, 1), s.spoke), (1.0, False))


class TestMic(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-mic-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        for name, value in (('HOLD', 0.02), ('TAIL', 0.05), ('SHORTEST', 0.1)):
            p = mock.patch.object(mic, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.said, self.shown, self.logged, self.now, self.procs = queue.Queue(), queue.Queue(), [], [0.0], []

    def make(self, code=TALKS, stt=None, **sec):
        exe = os.path.join(self.dir, 'parec')
        with open(exe, 'w', encoding='utf-8') as f:
            f.write(code)
        os.chmod(exe, 0o700)
        self.stt = stt or FakeStt(text=' co mam  dziś? ', ms=5)

        def popen(cmd, **kw):
            self.procs.append(mic.subprocess.Popen(cmd, **kw))
            self.cmd = cmd
            return self.procs[-1]
        m = mic.Mic(sec, self.stt, self.said.put, on_change=lambda: self.shown.put((m.question() or {}).get('text')),
                    log=self.logged.append, popen=popen, which=lambda name: exe, watch=FakeWatch)
        self.addCleanup(m.close)
        return m

    def see(self, *texts):
        self.assertEqual([self.shown.get(timeout=5) for _ in texts], list(texts))

    def heard(self):
        with wave.open(io.BytesIO(self.stt.clips[-1])) as w:
            self.assertEqual((w.getframerate(), w.getnchannels(), w.getsampwidth()), (16000, 1, 2))
            return w.getnframes() / 16000

    def ended(self):
        self.assertEqual([p.poll() is None for p in self.procs], [False] * len(self.procs))

    def test_held_spoken_let_go(self):
        m = self.make()
        m.press()
        self.see('Słucham…')
        self.assertIn('Puść Super+Q', m.question()['note'])
        time.sleep(0.15)
        m.release()
        self.see('Rozpoznaję…', None)
        self.assertEqual(self.said.get(timeout=5), 'co mam dziś?')
        self.assertEqual(self.stt.woken, 1)  # the model loads while the owner speaks
        self.assertGreater(self.heard(), 0.1)
        self.assertNotIn('co mam', ''.join(self.logged))
        self.assertFalse([c for c in self.cmd if c.startswith('--device')])
        self.ended()

    def test_a_tap_opens_no_microphone(self):
        with mock.patch.object(mic, 'HOLD', 5):
            m = self.make()
            m.press()
            m.release()
            time.sleep(0.05)
        self.assertEqual((self.procs, self.stt.woken, self.shown.empty()), ([], 0, True))

    def test_esc_or_a_game_drops_the_recording(self):
        m = self.make(mic_source='kamera')
        m.press()
        self.see('Słucham…')
        m.enable(False)
        self.see(None)
        self.assertEqual((self.stt.clips, self.said.empty(), m.watch.wanted), ([], True, ['']))
        self.assertIn('--device=kamera', self.cmd)
        self.ended()

    def test_dropped_while_it_is_being_recognised(self):
        stt = FakeStt(error='silnik STT nie odpowiedział')
        stt.wait = threading.Event()
        m = self.make(stt=stt)
        m.press()
        self.see('Słucham…')
        time.sleep(0.15)
        m.release()
        self.see('Rozpoznaję…')
        m.enable(False)
        stt.wait.set()
        self.see(None)
        self.assertEqual((m.trouble(), self.said.empty()), (None, True))

    def test_silence_ends_it_while_the_key_is_still_down(self):
        m = self.make(STOPS, mic_silence=1)
        m.press()
        self.see('Słucham…', 'Rozpoznaję…', None)
        self.assertAlmostEqual(self.heard(), 2, delta=0.5)
        self.ended()

    def test_a_minute_at_most(self):
        with mock.patch.object(mic, 'LONGEST', 1):
            m = self.make(mic_silence=0)
            m.press()
            self.see('Słucham…', 'Rozpoznaję…', None)
        self.assertLess(self.heard(), 2.5)

    def test_what_goes_wrong_is_said(self):
        for code, sec, why in ((DEAD, {}, 'Nie mogę otworzyć mikrofonu.'), (STUCK, {}, 'Mikrofon nie daje dźwięku.')):
            with mock.patch.object(mic, 'START', 0.1):
                m = self.make(code, **sec)
                m.press()
                self.see(why)
                self.assertEqual(m.trouble(), why)
            self.ended()
        m = self.make(MUTED, mic_silence=0.5)
        with mock.patch.object(mic, 'UNHEARD', 0.5):
            m.press()
            self.see('Słucham…', 'Mikrofon milczy. Sprawdź, czy nie jest wyciszony.')
        m.which = lambda name: None
        m.press()
        self.see('Brakuje programu parec (pakiet libpulse), więc nie słyszę mikrofonu.')
        self.assertEqual(len(self.logged), 4)
        self.assertEqual(self.stt.clips, [])

    def test_nothing_understood_and_the_message_goes_away(self):
        m = self.make(stt=FakeStt(text='', ms=3))
        m.press()
        self.see('Słucham…')
        time.sleep(0.15)
        m.release()
        self.see('Rozpoznaję…', 'Nic nie usłyszałam.')
        self.assertTrue(self.said.empty())
        later = time.monotonic() + mic.SHOW + 1
        m.clock = lambda: later
        self.assertIsNone(m.question())

    def recognising(self):
        stt = FakeStt(text='pierwsze', ms=3)
        stt.wait = threading.Event()
        m = self.make(stt=stt)
        m.press()
        self.see('Słucham…')
        time.sleep(0.15)
        m.release()
        self.see('Rozpoznaję…')
        return m, stt

    def test_a_tap_meanwhile_leaves_the_bubble_to_the_recording_before(self):
        m, stt = self.recognising()
        with mock.patch.object(mic, 'HOLD', 5):
            m.press()
            m.cancel()  # Esc is about the key that is down, not about the one before
            stt.wait.set()
            self.see(None)
        self.assertEqual(self.said.get(timeout=5), 'pierwsze')
        self.assertIsNone(m.question())

    def test_switched_off_drops_also_the_one_before_a_tap(self):
        m, stt = self.recognising()
        with mock.patch.object(mic, 'HOLD', 5):
            m.press()
            m.release()
            m.enable(False)
            stt.wait.set()
            self.see(None)
        self.assertTrue(self.said.empty())
        end = time.time() + 5
        while m.takes and time.time() < end:
            time.sleep(0.005)
        self.assertEqual(m.takes, set())

    def test_trouble_is_over_when_the_microphone_hears_again_or_is_off(self):
        m = self.make(DEAD)
        m.press()
        self.see('Nie mogę otworzyć mikrofonu.')
        m.enable(False)
        self.assertIsNone(m.trouble())
        m.error = 'Mikrofon milczy.'
        with open(os.path.join(self.dir, 'parec'), 'w', encoding='utf-8') as f:
            f.write(TALKS)
        self.stt.answer = {'text': ''}
        m.press()
        self.see('Słucham…')
        time.sleep(0.15)
        m.release()
        self.see('Rozpoznaję…')
        self.assertIsNone(m.trouble())

    def test_an_earlier_recording_says_nothing_over_a_later_one(self):
        stt = FakeStt(text='pierwsze', ms=3)
        stt.wait = threading.Event()
        m = self.make(stt=stt)
        m.press()
        self.see('Słucham…')
        time.sleep(0.15)
        m.release()
        self.see('Rozpoznaję…')
        m.press()
        self.see('Słucham…')
        stt.wait.set()
        self.assertEqual(self.said.get(timeout=5), 'pierwsze')  # it is not lost either
        self.assertEqual(m.question()['text'], 'Słucham…')


if __name__ == '__main__':
    unittest.main()
