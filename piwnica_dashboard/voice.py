"""Wise One's voice: her answers read aloud by a speech server on this computer.

Any server with OpenAI's `POST /v1/audio/speech` will do, over http:// or on a Unix socket (unix:/path). With `voice_command` the dashboard starts it when the owner writes to her, so it loads
while she thinks, and stops it after `voice_idle_min` minutes without a word, when a game starts and with
the dashboard: the memory of the graphics card is hers only while she talks.

An answer is read sentence by sentence, and a sentence plays while the rest of it is still being made (raw
PCM as it comes; a server that only has whole WAVs works too). Two threads, both living as long as the
dashboard: one talks to the server (and is the server's parent -- a sandbox started with `bwrap
--die-with-parent` ends with the *thread* that started it), one plays. No GTK and no file with her words here.
"""
import http.client
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import unicodedata
from urllib.parse import urlsplit

from .wise_one import in_quiet

SENTENCE_MIN = 16  # shorter ones go together with the next: the models stumble over a lone "Hej."
TEXT_MAX = 1200
START_WAIT = 40  # s for the server to load
SPARE = 0.1  # the part of a sentence to have before it starts, over what the server's speed asks for
GUARD_WAIT = 10  # s for voice_guard to say whether the graphics card is free
BUSY = 2  # its exit code for a card that another program has
FAR_AGAIN = 60  # s before voice_player is tried again after it failed
FAR_WAKE = 15  # s for voice_player_wake to connect the speaker, and for which its answer holds
PACE = 11  # characters a second, to guess how long a sentence will be


def speakable(text):
    """The words of an answer without what cannot be read aloud: links, markdown, emoji, quotes."""
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text or '')
    text = re.sub(r'https?://\S+', 'link', text)
    text = re.sub(r'#(\d)', r'numer \1', text)
    text = re.sub(r'(?<![\d.])(\d)\.(\d{1,2})(?![\d.]|\w)', r'\1 \2', text)  # a version, "Opus 5.6"
    text = re.sub(r'(?m)^[ \t]*[-•–—][ \t]+', '', text)  # a list
    text = re.sub(r'[ \t]+[–—-][ \t]+', ', ', text)
    text = re.sub(r'(?<!\S)[:;]-?[3DP)(](?!\w)', '', text)  # :3 and the like
    text = re.sub(r'[„”“"«»*`#>|~]', '', text).replace('_', ' ')
    text = ''.join(c for c in text if unicodedata.category(c) not in ('So', 'Sk', 'Cs', 'Co', 'Cn') and c not in '\ufe0f\u200d')
    return text.strip()[:TEXT_MAX]


def sentences(text):
    out = []
    for line in speakable(text).splitlines():
        for s in re.split(r'(?<=[.!?…])\s+', ' '.join(line.split())):
            if not re.search(r'\w', s):
                continue
            if s[-1] not in '.!?…,:;':
                s += '.'
            if out and len(out[-1]) < SENTENCE_MIN:
                out[-1] += ' ' + s
            else:
                out.append(s)
    return out


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__('localhost', timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def connection(url, timeout):
    """(connection, the path everything is under) for http://, https:// and unix:/path."""
    if url.startswith('unix:'):
        return UnixConnection(os.path.expanduser(url[5:]), timeout), ''
    u = urlsplit(url)
    con = http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection
    return con(u.netloc, timeout=timeout), u.path.rstrip('/')


def alive(url):
    con, base = connection(url, 2)
    try:
        con.request('GET', base + '/health')
        return con.getresponse().status < 500
    except (OSError, http.client.HTTPException):
        return False
    finally:
        con.close()


def wav_start(data):
    """(sample rate, where the samples start) of a mono 16-bit WAV, or None when the header is not all there."""
    at = data.find(b'data', 12)
    return (int.from_bytes(data[24:28], 'little'), at + 8) if 36 <= at <= len(data) - 8 else None


def speech(url, body, rate=24000, timeout=60):
    """The sound for the request as it comes: first the sample rate (`rate` when the server does not say), then
    pieces of 16-bit mono PCM."""
    con, base = connection(url, timeout)
    try:
        con.request('POST', base + '/v1/audio/speech', json.dumps(body), {'Content-Type': 'application/json'})
        r = con.getresponse()
        if r.status != 200:
            raise ValueError(f'the speech server answered {r.status}')
        data = r.read1(65536)
        if data[:4] == b'RIFF':
            while (head := wav_start(data)) is None:
                more = r.read1(65536)
                if not more:
                    raise ValueError('the speech server sent half a WAV')
                data += more
            rate, at = head
            data = data[at:]
        else:
            rate = int(r.headers.get('X-Audio-Sample-Rate') or rate)
        yield rate
        while data:
            yield data
            data = r.read1(65536)
    finally:
        con.close()  # also when nobody wants the rest: the server stops at its next write


def player(rate, volume, which=shutil.which):
    """The command that plays 16-bit mono PCM from stdin at `volume` (0..1), or None."""
    exe = which('paplay') or which('pacat')
    volume = max(0.0, min(1.0, float(volume)))
    return exe and [exe, '--raw', f'--rate={rate}', '--channels=1', '--format=s16le', f'--volume={int(volume * 65536)}',
                    '--latency-msec=200', '--client-name=piwnica-dashboard']


def own_player(cmd, rate, volume):
    """[wise_one] voice_player with {rate} and {volume} (0..100) filled in: another room's speaker, over ssh say."""
    fill = {'{rate}': str(rate), '{volume}': str(round(max(0.0, min(1.0, float(volume))) * 100))}
    out = [os.path.expanduser(c) for c in cmd]
    for k, v in fill.items():
        out = [c.replace(k, v) for c in out]
    return out


class Clip:
    """A sentence on its way from the server to the player: PCM pieces, None at its end."""

    def __init__(self, turn, rate):
        self.turn, self.rate, self.pieces = turn, rate, queue.Queue()
        self.again, self.ended = (), False  # pieces to play again from the start; its end has been taken


class Voice:
    def __init__(self, sec, on=lambda: True, log=print, speech=speech, alive=alive, popen=subprocess.Popen, which=shutil.which,
                 clock=time.time, sleep=time.sleep, run=subprocess.run):
        # on(): may she be heard right now (the switch in the config, no game)
        self.sec, self.on, self.log, self.popen, self.which = sec, on, log, popen, which
        self.speech, self.alive, self.clock, self.sleep, self.run = speech, alive, clock, sleep, run
        self.url = sec['voice_url']
        self.jobs, self.clips = queue.Queue(), queue.Queue()
        self.turn = 0  # what was made for an earlier turn is not played any more
        self.server = self.playing = self.error = None
        self.used, self.closed, self.warm = clock(), False, False
        self.refused, self.busy = None, False  # voice_guard: the turn it said no to; another program has the graphics card
        self.here_until, self.far_down = 0, False  # voice_player failed: this computer's own speakers till then
        self.waking, self.woken = None, 0  # voice_player_wake: its thread, and when it was started
        self.pace = 1.3  # seconds the server needs for a second of speech, as measured on the last sentence
        self.lock = threading.Lock()

    @classmethod
    def from_config(cls, sec, on, log=print):
        """None without a voice_url. [wise_one] voice itself is asked through on(), so it works without a restart."""
        if not sec.get('voice_url'):
            return None
        v = cls(sec, on, log)
        for fn in (v._make_all, v._play_all):
            threading.Thread(target=fn, daemon=True).start()
        return v

    # -- for the main loop, none of these waits --------------------------------------------------------
    def allowed(self):
        return self.on() and not in_quiet(self.clock(), self.sec.get('quiet_hours', [23, 8]))

    def wake(self):
        """The owner has written: she will have something to say in a moment."""
        self.hush()
        if self.allowed():
            self._wake_far()
            self.jobs.put(('wake', self.turn, ''))

    def say(self, text):
        self.hush()
        if self.allowed():
            if self.clock() >= self.here_until:  # known to be off: no second wait for it before the answer
                self._wake_far()
            for s in sentences(text):
                self.jobs.put(('say', self.turn, s))

    def _wake_far(self):
        """voice_player_wake in a thread of its own: the other speaker connects while she thinks."""
        if not self.sec.get('voice_player') or not self.sec.get('voice_player_wake'):
            return
        if (self.waking is not None and self.waking.is_alive()) or self.clock() - self.woken < FAR_WAKE:
            return
        self.woken = self.clock()
        self.waking = threading.Thread(target=self._far_ready, daemon=True)
        self.waking.start()

    def _far_ready(self):
        """Asks for the speaker; 0 = it is there, so a failure from before no longer counts."""
        cmd = [os.path.expanduser(c) for c in self.sec['voice_player_wake']]
        try:
            code = self.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=FAR_WAKE).returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            code = type(e).__name__
        if code == 0:
            self.here_until = 0
        else:
            self._far_off(f'{cmd[0]} (wake)', code)

    def _far_off(self, who, code):
        self.here_until = self.clock() + FAR_AGAIN
        if not self.far_down:  # a speaker that is off is no trouble, only worth a line
            self.log(f'piwnica-dashboard: voice: {who} ended with {code}, speaking from this computer')
        self.far_down = True

    def hush(self):
        """Quiet now: what plays stops, what waits is dropped."""
        with self.lock:
            self.turn += 1
            p = self.playing
        if p is not None and p.poll() is None:
            p.terminate()

    def release(self):
        """Quiet, and the graphics card back (a game has started)."""
        self.hush()
        self.jobs.put(('release', self.turn, ''))

    def close(self):
        self.closed = True
        self.hush()
        self._stop_server()

    # -- the thread that makes the sound ---------------------------------------------------------------
    def _make_all(self):
        while not self.closed:
            try:
                job = self.jobs.get(timeout=20)
            except queue.Empty:
                job = None
            try:
                self.make(job)
            except Exception as e:  # noqa: BLE001 -- she stays silent, the bubble has the words
                self._trouble(f'{type(e).__name__}: {e}')

    def make(self, job):
        """One job, or None when nothing came for a while."""
        if job is None:
            if self.server is not None and self.clock() - self.used > float(self.sec.get('voice_idle_min', 10)) * 60:
                self._stop_server()
            return
        kind, turn, text = job
        if kind == 'release':
            self._stop_server()
        elif turn == self.turn and self.allowed():
            self.used = self.clock()
            if self._ready() and (kind == 'say' or (self.server is not None and not self.warm)):
                self._read(turn, text) if kind == 'say' else self._warm_up()
            self.used = self.clock()

    def _ready(self):
        """The server answers; started when it is ours to start."""
        if self.alive(self.url):
            return True
        cmd = self.sec.get('voice_command') or []
        if not cmd:
            self._trouble(f'no speech server at {self.url}')
            return False
        if self.server is None or self.server.poll() is not None:
            if not self._card_free() or self.closed or not self.allowed():  # a game may have started meanwhile
                return False
            self.warm = False
            try:
                self.server = self.popen([os.path.expanduser(c) for c in cmd], stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError as e:
                self._trouble(f'voice_command: {e}')
                return False
        end = self.clock() + START_WAIT
        while self.clock() < end and not self.closed:
            if self.server is None or self.server.poll() is not None:
                self._trouble('voice_command ended before it answered')
                self.server = None
                return False
            if self.alive(self.url):
                return True
            self.sleep(0.3)
        self._trouble(f'the speech server did not answer in {START_WAIT} s')
        self._stop_server()
        return False

    def _card_free(self):
        """[wise_one] voice_guard, asked right before the server would start: 0 = the graphics card is free. With any other
        answer, or none, she has only the bubble: two models at once on one card are worse than her silence."""
        cmd = self.sec.get('voice_guard') or []
        if not cmd:
            return True
        turn = self.turn
        if self.refused == turn:  # asked once for an answer, not for each of its sentences
            return False
        code = trouble = None
        try:
            code = self.run([os.path.expanduser(c) for c in cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=GUARD_WAIT).returncode
        except subprocess.TimeoutExpired:
            trouble = f'voice_guard did not answer in {GUARD_WAIT} s'
        except OSError as e:
            trouble = f'voice_guard: {e}'
        if code not in (None, 0, BUSY):
            trouble = f'voice_guard ended with {code}'
        if code != 0:
            self.refused = turn
        if code == BUSY and not self.busy:  # no trouble, only worth a line
            self.log('piwnica-dashboard: voice: the graphics card is busy, answering in the bubble only')
        self.busy = code == BUSY
        if code != 0:  # a yes says nothing about the server yet
            self._trouble(trouble)
        return code == 0

    def _ask(self, text):
        return self.speech(self.url, dict(
            {'model': self.sec.get('voice_model', 'tts'), 'input': text, 'response_format': 'pcm', 'stream_format': 'audio'},
            **({'voice': self.sec['voice_name']} if self.sec.get('voice_name') else {})),
            rate=int(self.sec.get('voice_rate', 24000)))

    def _warm_up(self):
        """A server just started loads its model for the first words: they may as well be nobody's."""
        for _ in self._ask('Już myślę.'):
            pass
        self.warm = True

    def _read(self, turn, text):
        """One sentence: handed to the player as soon as the rest will be made while it plays."""
        sound = self._ask(text)
        clip = Clip(turn, next(sound))
        lead = min(1.0, max(0.0, 1 - 1 / self.pace) + SPARE)  # of the sentence; slower than speech = more of it first
        wait, handed = int(lead * len(text) / PACE * clip.rate) * 2, False
        began = size = first = 0
        try:
            for piece in sound:
                if turn != self.turn:
                    return
                clip.pieces.put(piece)
                wait -= len(piece)
                began = began or self.clock()
                size += len(piece)
                first = first or size
                if wait <= 0 and not handed:
                    handed = True
                    self.clips.put(clip)
            if not handed:
                self.clips.put(clip)
            if size > first + clip.rate:  # half a second more than the first piece: enough to tell
                self.pace = max(0.1, (self.clock() - began) * clip.rate * 2 / (size - first))
            self.warm = True
            self._trouble(None)
        finally:  # also when it broke off: the player must not wait for more
            clip.pieces.put(None)
            sound.close()

    def _stop_server(self):
        p, self.server = self.server, None
        if p is None or p.poll() is not None:
            return
        p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()

    # -- the thread that plays it ----------------------------------------------------------------------
    def _play_all(self):
        while not self.closed:
            try:
                self.play(self.clips.get())
            except Exception as e:  # noqa: BLE001
                self._trouble(f'{type(e).__name__}: {e}')

    def play(self, clip):
        """The clip on voice_player, and on this computer when that has no speaker for it right now."""
        volume, far = self.sec.get('voice_volume', 0.8), self.sec.get('voice_player') or []
        waking = self.waking
        if far and waking is not None:
            waking.join(FAR_WAKE)  # the speaker is just connecting: better a moment later than from the wrong room
        if far and self.clock() >= self.here_until:
            heard, code = [], None
            try:
                code = self._play_on(own_player(far, clip.rate, volume), clip, heard)
            except OSError as e:
                code = e
            if code is None or clip.turn != self.turn:  # hushed: says nothing about the speaker
                return
            if code == 0:
                if self.far_down:
                    self.log(f'piwnica-dashboard: voice: {far[0]} plays again')
                self.far_down = False
                return
            self._far_off(far[0], code)
            clip.again = heard  # from its start: nobody has heard it
        cmd = player(clip.rate, volume, self.which)
        if cmd is None:
            self._trouble('no paplay or pacat')
            return
        code = self._play_on(cmd, clip)
        if code and clip.turn == self.turn:
            self._trouble(f'{os.path.basename(cmd[0])} ended with {code}')

    def _play_on(self, cmd, clip, heard=None):
        """Feeds the clip to a player; its exit code, None when she was hushed first. `heard` collects the pieces."""
        with self.lock:
            if clip.turn != self.turn or not self.allowed():
                return None
            p = self.playing = self.popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for piece in self._pieces(clip):
                if heard is not None:
                    heard.append(piece)
                if p.poll() is not None:
                    break
                p.stdin.write(piece)
                p.stdin.flush()
            p.stdin.close()
        except BrokenPipeError:  # hush() ended the player, or it ended by itself
            pass
        try:
            return p.wait()
        finally:
            self.playing = None

    def _pieces(self, clip):
        yield from clip.again
        while clip.turn == self.turn and not clip.ended:
            try:
                piece = clip.pieces.get(timeout=1)
            except queue.Empty:
                continue
            if piece is None:
                clip.ended = True
            else:
                yield piece

    def _trouble(self, what):
        what = what and what[:160]
        if what and what != self.error:
            self.log(f'piwnica-dashboard: voice: {what}')
        self.error = what
