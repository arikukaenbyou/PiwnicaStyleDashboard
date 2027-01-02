"""stt.py: the speech-to-text worker. No model here: a small Python program stands in for faster-whisper."""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from piwnica_dashboard import stt

HEAD = 'import json, sys, time\ndef out(d):\n    print(json.dumps(d), flush=True)\n'
GOOD = HEAD + 'out({"ready": True})\nfor line in sys.stdin:\n    out({"ok": True, "text": " cześć ", "ms": 5})\n'
DEAF = HEAD + 'out({"ready": True})\nfor line in sys.stdin:\n    time.sleep(60)\n'
STUCK = HEAD + 'time.sleep(60)\n'
BROKEN = HEAD + 'sys.stderr.write("nie ma modelu")\nsys.exit(1)\n'
LOUD = HEAD + 'out({"ready": True})\nfor line in sys.stdin:\n    sys.stderr.write("x" * 300000)\n    out({"ok": True, "text": "a", "ms": 1})\n'
CLIP = b'RIFF' + bytes(200)


class TestTranscriber(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-stt-')
        self.addCleanup(shutil.rmtree, self.dir, True)

    def make(self, code):
        p = mock.patch.object(stt, '_WORKER_CODE', code)
        p.start()
        self.addCleanup(p.stop)
        t = stt.Transcriber({'stt_python': sys.executable, 'stt_models_dir': self.dir}, log=lambda s: None,
                            env=dict(os.environ, XDG_RUNTIME_DIR=self.dir))
        self.addCleanup(t.close)
        return t

    def clips_left(self):
        return [f for _, _, files in os.walk(self.dir) for f in files]

    def test_the_worker_stays_for_the_next_clip_and_the_recording_does_not(self):
        t = self.make(GOOD)
        self.assertEqual(t.transcribe(CLIP), {'text': 'cześć', 'ms': 5})
        first = t.proc
        t.transcribe(CLIP)
        self.assertIs(t.proc, first)
        self.assertEqual(self.clips_left(), [])

    def test_a_worker_that_says_nothing_is_given_up(self):
        for code, limit in ((DEAF, 'REPLY_MAX'), (STUCK, 'START_MAX')):
            t = self.make(code)
            with mock.patch.object(stt, limit, 0.3):
                t0 = time.time()
                self.assertIn('error', t.transcribe(CLIP))
            self.assertLess(time.time() - t0, 5)
            self.assertIsNone(t.proc)
            self.assertEqual(self.clips_left(), [])

    def test_a_clip_that_cannot_be_read_does_not_keep_the_model_loaded(self):
        t = self.make(GOOD)
        t.transcribe(CLIP)
        first = t.timer
        with mock.patch.object(t, '_ask', side_effect=OSError('x')):
            self.assertIn('error', t.transcribe(CLIP))
        self.assertIsNotNone(t.timer)
        self.assertIsNot(t.timer, first)

    def test_loaded_while_the_owner_still_speaks_and_let_go_when_nothing_comes(self):
        t = self.make(GOOD)
        t.wake()
        first = t.proc
        self.assertTrue(t.ready)
        self.assertIsNotNone(t.timer)
        self.assertEqual(t.transcribe(CLIP)['text'], 'cześć')
        self.assertIs(t.proc, first)
        t = self.make(BROKEN)
        t.wake()
        self.assertIsNone(t.timer)

    def test_release_does_not_wait_for_a_clip(self):
        t, got = self.make(DEAF), []
        th = threading.Thread(target=lambda: got.append(t.transcribe(CLIP)))
        th.start()
        until = time.time() + 5
        while not t.ready and time.time() < until:
            time.sleep(0.01)
        t0 = time.time()
        t.release()
        self.assertLess(time.time() - t0, 0.5)
        th.join(5)
        self.assertIn('error', got[0])

    def test_why_it_did_not_start(self):
        self.assertIn('nie ma modelu', self.make(BROKEN).transcribe(CLIP)['error'])

    def test_a_worker_with_much_to_complain_about_does_not_get_stuck(self):
        self.assertEqual(self.make(LOUD).transcribe(CLIP), {'text': 'a', 'ms': 1})

    def test_closed_means_no_new_worker(self):
        t = self.make(GOOD)
        t.close()
        self.assertIn('error', t.transcribe(CLIP))
        self.assertIsNone(t.proc)


if __name__ == '__main__':
    unittest.main()
