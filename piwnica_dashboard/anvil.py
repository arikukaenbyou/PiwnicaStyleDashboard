"""The anvil: a hammer strike with sparks when a task gets closed in Vikunja (collect/vikunja.py:
ClosedTasks). One strike however many were closed, and no task title -- the screen may be streamed.

Pure cairo and stdlib (no GTK): scene.py draws the frames, app.py ticks AnvilWatch. The sound is off
by default ([anvil] sound), synthesised here (no audio file in the repo) and silent at night.
"""
import io
import math
import os
import random
import shutil
import struct
import subprocess
import time
import wave

import cairo

from .collect.vikunja import ClosedTasks
from .wise_one import in_quiet

BOX = (220, 170)   # w, h of the animation
FRAMES = 42        # ~1.4 s at 30 fps
IMPACT = 10        # the frame the hammer lands
ACCENT = (0.0, 1.0, 0.4)
SPARK = (1.0, 0.82, 0.3)
RATE = 22050


def draw(cr, box, frame):
    """One frame of the strike inside box = (x, y, w, h); nothing is painted outside it."""
    x, y, w, h = box
    alpha = min(1.0, (frame + 1) / 4, (FRAMES - frame) / 10)
    cr.save()
    cr.rectangle(x, y, w, h)
    cr.clip()
    cr.set_operator(cairo.OPERATOR_OVER)
    cr.translate(x + w / 2, y + h - 66)  # the middle of the anvil's face

    # anvil: horn to the left, waist, foot
    for i, (px, py) in enumerate(((-84, 4), (-40, 0), (56, 0), (56, 18), (24, 22), (18, 40), (40, 48), (40, 58),
                                  (-40, 58), (-40, 48), (-18, 40), (-24, 22), (-44, 18))):
        cr.line_to(px, py) if i else cr.move_to(px, py)
    cr.close_path()
    cr.set_source_rgba(0.06, 0.12, 0.07, 0.94 * alpha)
    cr.fill_preserve()
    cr.set_line_width(2)
    cr.set_source_rgba(*ACCENT, 0.8 * alpha)
    cr.stroke()

    # hammer: swings down onto the face, bounces back a little
    if frame < IMPACT:
        lift = 1 - (frame / IMPACT) ** 2
    else:
        lift = 0.28 * math.sin(math.pi * min(1.0, (frame - IMPACT) / 14))
    cr.save()
    cr.translate(72, -16)      # the hand
    cr.rotate(lift * 1.25)     # clockwise: the head goes up and over
    cr.set_line_width(7)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_source_rgba(*ACCENT, 0.55 * alpha)
    cr.move_to(0, 0)
    cr.line_to(-62, 0)
    cr.stroke()
    cr.rectangle(-78, -18, 24, 34)  # the head; at rest its lower side is on the face
    cr.set_source_rgba(0.1, 0.2, 0.12, 0.96 * alpha)
    cr.fill_preserve()
    cr.set_line_width(2)
    cr.set_source_rgba(*ACCENT, 0.9 * alpha)
    cr.stroke()
    cr.restore()

    if frame >= IMPACT:
        t = frame - IMPACT
        life = max(0.0, 1 - t / (FRAMES - IMPACT - 4))
        if t < 8:  # flash at the point of impact
            g = cairo.RadialGradient(6, 0, 0, 6, 0, 40)
            g.add_color_stop_rgba(0, 1, 0.97, 0.8, 0.9 * (1 - t / 8))
            g.add_color_stop_rgba(1, *SPARK, 0)
            cr.set_source(g)
            cr.arc(6, 0, 40, 0, 2 * math.pi)
            cr.fill()
        rnd = random.Random(853)  # the same spray every frame
        cr.set_line_width(2)
        for _ in range(28):
            a, v = rnd.uniform(math.pi * 1.04, math.pi * 1.96), rnd.uniform(2.0, 6.5)
            vx, vy = math.cos(a) * v, math.sin(a) * v
            at = lambda s: (6 + vx * s, vy * s + 0.16 * s * s)  # noqa: E731, B023 -- used at once
            cr.set_source_rgba(*SPARK, life)
            cr.move_to(*at(max(0, t - 2)))
            cr.line_to(*at(t))
            cr.stroke()
    cr.restore()


def strike_wav(volume, rate=RATE, seconds=0.9):
    """A struck anvil as WAV bytes: a noise click and a few inharmonic partials dying away."""
    rnd = random.Random(853)
    peak = 32000 * max(0.0, min(1.0, float(volume)))
    partials = ((523, 0.25, 0.18), (1320, 0.35, 0.35), (2093, 0.25, 0.28), (3350, 0.15, 0.12))
    frames = bytearray()
    for i in range(int(rate * seconds)):
        t = i / rate
        s = sum(a * math.sin(2 * math.pi * f * t) * math.exp(-t / d) for f, a, d in partials)
        s += 0.6 * rnd.uniform(-1, 1) * math.exp(-t / 0.006)
        frames += struct.pack('<h', int(peak * max(-1.0, min(1.0, s))))
    out = io.BytesIO()
    with wave.open(out, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return out.getvalue()


def play_strike(volume, env=os.environ, which=shutil.which, spawn=subprocess.Popen):
    """Plays the strike through PipeWire / PulseAudio without waiting; None, or why it could not."""
    exe = which('paplay') or which('pw-play')
    if not exe:
        return 'no paplay or pw-play'
    path = os.path.join(env.get('XDG_RUNTIME_DIR') or f'/tmp/piwnica-dashboard-{os.getuid()}',
                        'piwnica-dashboard', 'anvil.wav')
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(path, 'wb') as f:
            f.write(strike_wav(volume))
        spawn([exe, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        return f'{type(e).__name__}: {e}'[:120]
    return None


class AnvilWatch:
    """[anvil]: asks ClosedTasks and, for news, calls strike() (True when it was shown) and the sound."""

    def __init__(self, sec, tasks, strike, play=play_strike, clock=time.time, log=print):
        self.sec, self.tasks, self.strike, self.play, self.clock, self.log = sec, tasks, strike, play, clock, log
        self.error = None

    @classmethod
    def from_config(cls, cfg, strike, log=print):
        """None when it is off or there is no Vikunja ([wise_one] vikunja_url; Wise One itself may be off)."""
        sec, vik = cfg.get('anvil') or {}, cfg.get('wise_one') or {}
        if not sec.get('enabled', True) or not vik.get('vikunja_url'):
            return None
        tasks = ClosedTasks(vik['vikunja_url'], vik.get('token_file', '~/.config/piwnica-dashboard/vikunja.token'),
                            interval=max(30, int(sec.get('interval', 60))))
        return cls(sec, tasks, strike, log=log)

    def tick(self):
        closed = self.tasks.closed()
        err = self.tasks.error
        if closed and self.strike() and self.sec.get('sound') \
                and not in_quiet(self.clock(), self.sec.get('quiet_hours', [22, 8])):
            err = self.play(self.sec.get('volume', 0.5)) or err
        if err != self.error:
            self.error = err
            if err:
                self.log(f'piwnica-dashboard: anvil: {err}')
        return True
