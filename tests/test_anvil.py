"""The anvil: what counts as a newly closed task, the sound's rules and the frames (pure cairo)."""
import io
import os
import tempfile
import time
import unittest
import urllib.parse
import wave

import cairo
import numpy as np

from piwnica_dashboard import anvil, config
from piwnica_dashboard.collect.vikunja import ClosedTasks
from piwnica_dashboard.collector import DemoCollector
from piwnica_dashboard.scene import Scene

from .test_layout_scene import example_mask

NOON = time.mktime((2027, 1, 15, 12, 0, 0, 0, 0, -1))
NIGHT = time.mktime((2027, 1, 15, 22, 30, 0, 0, 0, -1))


def done(n):
    return [{'id': n, 'title': 'sekret', 'done_at': f'2027-01-15T10:00:{n:02d}Z'}]


class TestClosedTasks(unittest.TestCase):
    def setUp(self):
        self.tok = os.path.join(tempfile.mkdtemp(), 'v.token')
        with open(self.tok, 'w') as f:
            f.write('secret\n')
        self.now, self.answer, self.urls = NOON, done(1), []

        def fetch(url, headers=None, timeout=None):
            self.urls.append(url)
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        self.c = ClosedTasks('https://v.example/', self.tok, interval=60, background=False, fetch=fetch,
                             clock=lambda: self.now)

    def look(self, answer, after=60):
        self.now += after
        self.answer = answer
        return self.c.closed()

    def test_first_read_only_sets_the_mark_and_a_series_is_one_strike(self):
        self.assertFalse(self.look(done(1)))
        self.assertFalse(self.look(done(1)))
        self.assertTrue(self.look(done(7)))  # several closed: the newest moved once
        self.assertFalse(self.look(done(7)))
        self.assertFalse(self.look(done(3)))  # the newest was reopened
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.urls[0]).query))
        self.assertEqual((q['filter'], q['sort_by'], q['order_by']), ('done = true', 'done_at', 'desc'))

    def test_nothing_done_yet_then_the_first_one_strikes(self):
        self.assertFalse(self.look([]))
        self.assertTrue(self.look(done(1)))

    def test_what_was_closed_during_an_outage_is_not_replayed(self):
        self.look(done(1))
        self.assertFalse(self.look(OSError('HTTP 502')))
        self.assertIn('HTTP 502', self.c.error)
        self.assertEqual(self.c.poller.interval, 120)
        self.assertTrue(self.look(done(2), after=120))  # a short blip: still news
        self.look(OSError('down'))
        self.assertFalse(self.look(done(9), after=3600))  # after an hour: only the new mark
        self.assertTrue(self.look(done(10)))

    def test_no_token_asks_nothing(self):
        env = os.environ.pop('VIKUNJA_API_TOKEN', None)
        try:
            os.unlink(self.tok)
            self.assertFalse(self.look(done(1)))
            self.assertIn('no token', self.c.error)
            self.assertEqual(self.urls, [])
        finally:
            if env is not None:
                os.environ['VIKUNJA_API_TOKEN'] = env


class Tasks:
    error = None

    def __init__(self):
        self.answers = []

    def closed(self):
        return self.answers.pop(0) if self.answers else False


class TestWatch(unittest.TestCase):
    def run_watch(self, sec, at=NOON, shown=True):
        strikes, sounds, tasks = [], [], Tasks()
        tasks.answers = [True, False]
        w = anvil.AnvilWatch(sec, tasks, lambda: strikes.append(1) or shown, play=sounds.append,
                             clock=lambda: at, log=lambda s: None)
        w.tick()
        w.tick()
        return len(strikes), sounds

    def test_sound_is_off_by_default_and_silent_at_night(self):
        self.assertEqual(self.run_watch(config.DEFAULTS['anvil']), (1, []))
        on = dict(config.DEFAULTS['anvil'], sound=True, volume=0.3)
        self.assertEqual(self.run_watch(on), (1, [0.3]))
        self.assertEqual(self.run_watch(on, at=NIGHT), (1, []))
        self.assertEqual(self.run_watch(dict(on, quiet_hours=[]), at=NIGHT), (1, [0.3]))
        self.assertEqual(self.run_watch(on, shown=False), (1, []))  # not on screen: no sound either

    def test_needs_vikunja_but_not_wise_one(self):
        cfg = config.load(os.path.join(tempfile.mkdtemp(), 'c.toml'))
        self.assertIsNone(anvil.AnvilWatch.from_config(cfg, lambda: True))
        cfg['wise_one']['vikunja_url'] = 'https://v.example'
        self.assertIsNotNone(anvil.AnvilWatch.from_config(cfg, lambda: True))
        cfg['anvil']['enabled'] = False
        self.assertIsNone(anvil.AnvilWatch.from_config(cfg, lambda: True))

    def test_wav_follows_the_volume(self):
        def peak(volume):
            with wave.open(io.BytesIO(anvil.strike_wav(volume))) as w:
                return int(np.abs(np.frombuffer(w.readframes(w.getnframes()), '<i2').astype(int)).max())
        self.assertEqual(peak(0), 0)
        self.assertLess(peak(0.2), peak(1.0))

    def test_player(self):
        d, calls = tempfile.mkdtemp(), []
        self.assertIn('paplay', anvil.play_strike(0.5, which=lambda n: None))
        self.assertIsNone(anvil.play_strike(0.5, env={'XDG_RUNTIME_DIR': d}, which=lambda n: f'/bin/{n}',
                                            spawn=lambda cmd, **kw: calls.append(cmd)))
        self.assertEqual(calls, [['/bin/paplay', os.path.join(d, 'piwnica-dashboard', 'anvil.wav')]])


class TestSceneStrike(unittest.TestCase):
    def frame(self, scene):
        out = cairo.ImageSurface(cairo.FORMAT_ARGB32, scene.W, scene.H)
        scene.draw(cairo.Context(out))
        return np.frombuffer(out.get_data(), np.uint8).reshape(scene.H, scene.W, 4).copy()

    def test_strike_is_drawn_off_the_character_and_ends(self):
        holdout, mask = example_mask()
        scene = Scene(1200, 1920, holdout=holdout, collector=DemoCollector(), bar_fx=False)
        before = self.frame(scene)
        self.assertTrue(scene.strike())
        x, y, w, h = scene.hammer_box
        dirty = (x, y, w + 1, h + 1)  # tick() rounds the rectangles up
        self.assertFalse(mask[y:y + h, x:x + w].any())
        for _ in range(anvil.IMPACT + 2):
            self.assertIn(dirty, scene.tick())
        scene.pulses, scene.pads, scene.streams = [], [], []
        diff = (self.frame(scene) != before).any(axis=2)
        self.assertTrue(diff[y:y + h, x:x + w].any())
        diff[y:y + h, x:x + w] = False
        self.assertFalse(diff.any(), 'drawn outside its box')
        for _ in range(anvil.FRAMES):
            scene.tick()
        self.assertIsNone(scene.hammer)
        scene.pulses, scene.pads, scene.streams = [], [], []
        self.assertTrue((self.frame(scene) == before).all())
        self.assertNotIn(dirty, scene.tick())


if __name__ == '__main__':
    unittest.main()
