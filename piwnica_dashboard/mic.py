"""Talking to Wise One with the microphone: what is said while a key is held (hotkey.py) is recorded, recognised on
this computer (stt.py) and handed over like a typed sentence.

The microphone is open only while the key is down. The recording stays in this process's memory; stt.py keeps it in
a private file in the runtime directory for as long as the recognition takes. Neither the sound nor the words are
ever logged. No GTK.
"""
import io
import os
import select
import shutil
import subprocess
import threading
import time
import wave

import numpy as np

from .hotkey import HeldKey, pretty

RATE = 16000  # Hz, what the speech model hears
SECOND = RATE * 2  # bytes: 16-bit, one channel
HOLD = 0.2  # s the key has to be down before the microphone opens: a tap does nothing
TAIL = 0.25  # s still recorded after the key is let go, for the end of the last word
SHORTEST = 0.3  # s: less is a slip of the finger
LONGEST = 60  # s
START = 3  # s for the microphone to give its first sound
UNHEARD = 8  # s of silence from the start before it gives up
DEAF = 10  # of 32768, loudest tenth of a second: a muted microphone
SHOW = 8  # s a message about trouble stays in the bubble


class Silence:
    """How long it has been quiet, by the sound itself: quiet is what stays near the softest tenth of what was heard so
    far. So the gain of the microphone, a fan or the click of the key do not matter."""
    STEP = SECOND // 10

    def __init__(self):
        self.rest, self.levels, self.peak = b'', [], 0.0
        self.quiet, self.spoke = 0.0, False  # s without speech at the end; was there any before

    def feed(self, data):
        data = self.rest + data
        end = len(data) - len(data) % self.STEP
        for i in range(0, end, self.STEP):
            part = np.frombuffer(data[i:i + self.STEP], dtype='<i2').astype(np.float32)
            level = float(np.sqrt(np.mean(part * part)))
            self.levels.append(level)
            self.peak = max(self.peak, level)
            floor = sorted(self.levels)[len(self.levels) // 10]
            if level <= max(2.5 * floor, DEAF):
                self.quiet += 0.1
            else:
                self.quiet, self.spoke = 0.0, True
        self.rest = data[end:]


def to_wav(pcm):
    out = io.BytesIO()
    with wave.open(out, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return out.getvalue()


def recorder(source='', which=shutil.which):
    """The command that writes the microphone to stdout as raw PCM, or None."""
    exe = which('parec')
    return exe and [exe, '--raw', f'--rate={RATE}', '--channels=1', '--format=s16le', '--latency-msec=50',
                    '--client-name=piwnica-dashboard', '--stream-name=Wise One'] + ([f'--device={source}'] if source else [])


class Trouble(Exception):
    """Why nothing came of it, in words for the bubble."""


class Take:
    """One time the key was held."""

    def __init__(self):
        self.up, self.gone = threading.Event(), threading.Event()  # let go; not wanted any more

    def drop(self):
        self.gone.set()
        self.up.set()


class Mic:
    def __init__(self, sec, stt, on_text, on_start=lambda: None, on_change=lambda: None, log=print,
                 popen=subprocess.Popen, which=shutil.which, clock=time.monotonic, watch=HeldKey):
        # on_text(words), on_start(), on_change(): called from the thread of the recording
        self.sec, self.stt, self.on_text, self.on_start, self.on_change = sec, stt, on_text, on_start, on_change
        self.log, self.popen, self.which, self.clock = log, popen, which, clock
        self.key = str(sec.get('mic_key') or '<Super>q')
        self.held = None  # the take whose key is (or was last) down, maybe only a tap
        self.take = None  # the last one that was more than a tap: the bubble is about it
        self.takes = set()  # those not done yet: one may be recorded while the one before is being recognised
        self.bubble, self.seq, self.error = None, 0, None
        self.lock = threading.Lock()
        self.watch = watch(self.press, self.release, self.cancel, log=log)

    # -- for the main loop, none of these waits --------------------------------------------------------
    def enable(self, on):
        """Listen to the key or leave it to everybody else. Switched off, what is not done yet is dropped."""
        self.watch.want(self.key if on else '')
        if not on:
            self.error = None
            self._drop_all()

    def question(self):
        """What the bubble says about the microphone right now, None = nothing (wise_one's own question stands)."""
        with self.lock:
            b = self.bubble
            if b is not None and b['until'] is not None and self.clock() > b['until']:
                b = self.bubble = None
            return b

    def trouble(self):
        return self.watch.error or self.error

    def close(self):
        self.watch.close()
        self._drop_all()

    def _drop_all(self):
        with self.lock:
            takes = list(self.takes)
        for t in takes:
            t.drop()

    # -- the key ---------------------------------------------------------------------------------------
    def press(self):
        t = Take()
        with self.lock:
            self.held = t
            self.takes.add(t)
        threading.Thread(target=self._run, args=(t,), name='mic', daemon=True).start()

    def release(self):
        t = self.held
        if t is not None:
            t.up.set()

    def cancel(self):
        t = self.held
        if t is not None:
            t.drop()

    # -- the thread of one recording -------------------------------------------------------------------
    def _run(self, t):
        try:
            if not t.up.wait(HOLD):
                with self.lock:
                    self.take = t
                self._listen(t)
        finally:
            with self.lock:
                self.takes.discard(t)

    def _listen(self, t):
        try:
            self.on_start()
            threading.Thread(target=self.stt.wake, name='stt-wake', daemon=True).start()  # loads while the owner speaks
            pcm = self._record(t)
            if t.gone.is_set() or pcm is None:
                self._say(t, None)
                return
            self._say(t, 'Rozpoznaję…', wait=True)
            r = self.stt.transcribe(to_wav(pcm))
            if t.gone.is_set():  # a game has started, or it was switched off
                self._say(t, None)
                return
            if r.get('error'):
                raise Trouble(f'Nie rozpoznałam tego: {r["error"]}.')
            self.error = None
            words = ' '.join(str(r.get('text') or '').split())
            if words:
                self.on_text(words)
                self._say(t, None)
            else:
                self._say(t, 'Nic nie usłyszałam.', until=SHOW)
        except Trouble as e:
            self._failed(t, str(e))
        except Exception as e:  # noqa: BLE001 -- said in the bubble; the next time may work
            self._failed(t, f'Mikrofon nie zadziałał: {type(e).__name__}: {e}'[:160])

    def _failed(self, t, why):
        if t.gone.is_set():
            self._say(t, None)
            return
        if why != self.error:
            self.log(f'piwnica-dashboard: mic: {why}')
        self.error = why
        self._say(t, why, until=SHOW)

    def _say(self, t, text, wait=False, note=None, until=None):
        """The bubble of take t; an earlier take says nothing over a later one."""
        with self.lock:
            if t is not self.take:
                return
            self.seq += 1
            self.bubble = text and {
                'id': f'mic#{self.seq}', 'kind': 'talk', 'head': 'Mikrofon', 'text': text, 'choices': [], 'wait': wait,
                'note': note, 'until': None if until is None else self.clock() + until}
        self.on_change()

    def _record(self, t):
        """The sound until the key is let go, it stays quiet or LONGEST is over; None when it is too short to mean it."""
        cmd = recorder(str(self.sec.get('mic_source') or ''), self.which)
        if cmd is None:
            raise Trouble('Brakuje programu parec (pakiet libpulse), więc nie słyszę mikrofonu.')
        silence, limit = Silence(), float(self.sec.get('mic_silence', 4))
        pcm, began, stop = bytearray(), self.clock(), None
        p = self.popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            fd = p.stdout.fileno()
            while not t.gone.is_set() and len(pcm) < LONGEST * SECOND:
                now = self.clock()
                if stop is None and t.up.is_set():
                    stop = now + TAIL
                if stop is not None and now >= stop:
                    break
                if not select.select([fd], [], [], 0.05)[0]:
                    if not pcm and now - began > START:
                        raise Trouble('Mikrofon nie daje dźwięku.')
                    continue
                piece = os.read(fd, 65536)
                if not piece:
                    if not pcm:
                        raise Trouble('Nie mogę otworzyć mikrofonu.')
                    break
                if not pcm:  # from here on it hears
                    self._say(t, 'Słucham…', wait=True, note=f'Puść {pretty(self.key)}, żeby wysłać. Esc przerywa.')
                pcm += piece
                silence.feed(piece)
                if limit > 0 and silence.quiet >= (limit if silence.spoke else max(limit, UNHEARD)):
                    break
        finally:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            p.stdout.close()
        if len(pcm) < SHORTEST * SECOND:
            return None
        if silence.peak < DEAF and not t.gone.is_set():
            raise Trouble('Mikrofon milczy. Sprawdź, czy nie jest wyciszony.')
        self.error = None  # it hears again
        return bytes(pcm[:len(pcm) - len(pcm) % 2])
