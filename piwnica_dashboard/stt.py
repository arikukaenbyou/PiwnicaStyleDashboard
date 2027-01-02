"""Local on-demand speech-to-text for Wise One (faster-whisper on CPU int8).

Pure logic, no GTK. Starts a lightweight worker subprocess on the first audio clip, keeps the model warm
in RAM for `stt_idle_min` minutes so follow-up voice turns finish in ~2-4 s, and stops the worker when idle
or during games so RAM returns to 0 MB. Audio bytes live only in a private 0600 temp file during decoding
and are unlinked right away.
"""
import json
import os
import subprocess
import tempfile
import threading
import time

from .private import write_bytes

DEFAULT_PROMPT = (
    'Wise One, Vikunja, Genesis, T3 Code, Piwnica, Home Assistant, Sonnet, Opus, Gemini, Neon, Proxmox, Luneta, Forgejo, '
    'Companion, Blue Archive, NTE.'
)
AUDIO_MAX = 4 * 1024 * 1024  # 4 MiB (~2 min of 16 kHz mono WAV)
START_MAX, REPLY_MAX = 45, 50  # s for loading the model and for one clip: together under the phone's 100 s

_WORKER_CODE = """\
import json, sys, time
from faster_whisper import WhisperModel

model_name, threads, prompt = sys.argv[1], int(sys.argv[2]), sys.argv[3]
m = WhisperModel(model_name, device='cpu', compute_type='int8', cpu_threads=threads, local_files_only=True)
sys.stdout.write(json.dumps({'ready': True}) + '\\n')
sys.stdout.flush()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        t0 = time.time()
        segs, _ = m.transcribe(req['path'], language='pl', vad_filter=True, initial_prompt=prompt, beam_size=1)
        text = ' '.join(s.text.strip() for s in segs).strip()
        out = {'ok': True, 'text': text, 'ms': round((time.time() - t0) * 1000)}
    except Exception as e:
        out = {'ok': False, 'error': f'{type(e).__name__}: {e}'[:160]}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + '\\n')
    sys.stdout.flush()
"""


def _runtime_dir(env=os.environ):
    return os.path.join(env.get('XDG_RUNTIME_DIR') or f'/tmp/piwnica-dashboard-{os.getuid()}', 'piwnica-dashboard')


class Transcriber:
    """Lazy idle-unloading faster-whisper worker for local Polish STT."""

    def __init__(self, sec=None, popen=subprocess.Popen, clock=time.time, log=print, env=os.environ):
        self.sec = sec or {}
        self.popen, self.clock, self.log, self.env = popen, clock, log, env
        self.lock = threading.Lock()  # one clip at a time; held while the worker thinks
        self.proc = None  # taken and given up under `swap` only, so that release() never waits for a clip
        self.swap = threading.Lock()
        self.ready = False
        self.used = 0.0
        self.timer = None
        self.closed = False

    def _python(self):
        cfg = os.path.expanduser(str(self.sec.get('stt_python') or ''))
        return cfg if os.path.isfile(cfg) and os.access(cfg, os.X_OK) else None

    def _models_dir(self):
        return os.path.expanduser(str(self.sec.get('stt_models_dir') or ''))

    def available(self):
        return bool(self.sec.get('stt', True)) and self._python() is not None and os.path.isdir(self._models_dir())

    def _ask(self, p, limit, line=None):
        """Writes `line` to the worker and reads its one-line answer, {} when there is none. A worker that says
        nothing for `limit` seconds is killed, which also ends the reading."""
        timer = threading.Timer(limit, p.kill)
        timer.daemon = True
        timer.start()
        try:
            if line is not None:
                p.stdin.write(line + '\n')
                p.stdin.flush()
            doc = json.loads(p.stdout.readline() or '{}')
        except (OSError, ValueError):
            return {}
        finally:
            timer.cancel()
        return doc if isinstance(doc, dict) else {}

    def _ensure_worker(self):
        """(worker, None) or (None, why not)."""
        p = self.proc
        if p is not None and self.ready and p.poll() is None:
            return p, None
        self._stop()
        py = self._python()
        if not py:
            return None, 'brak środowiska STT na tym komputerze'
        env = dict(self.env, HF_HOME=self._models_dir(), OMP_NUM_THREADS=str(int(self.sec.get('stt_threads', 8))))
        model = str(self.sec.get('stt_model') or 'medium')
        threads = str(int(self.sec.get('stt_threads', 8)))
        prompt = str(self.sec.get('stt_prompt') or DEFAULT_PROMPT)
        with tempfile.TemporaryFile() as err:  # a pipe nobody reads would fill up and stop the worker
            try:
                with self.swap:
                    if self.closed:
                        return None, 'STT zamyka się'
                    p = self.proc = self.popen([py, '-u', '-c', _WORKER_CODE, model, threads, prompt],
                                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                               text=True, env=env, start_new_session=True)
            except OSError as e:
                return None, f'nie mogę uruchomić STT: {e}'
            if not self._ask(p, START_MAX).get('ready'):
                self._stop(p)
                err.seek(0)
                why = err.read().decode(errors='replace').strip()[-140:]
                return None, f'silnik STT nie wstał: {why or "brak odpowiedzi"}'
        with self.swap:
            if self.proc is not p:  # let go while it was loading: a game, or the dashboard closes
                return None, 'STT zostało zwolnione'
            self.ready = True
        self.log(f'piwnica-dashboard: stt worker ready ({model})')
        return p, None

    def _idle_s(self):
        return max(30.0, float(self.sec.get('stt_idle_min', 10)) * 60.0)

    def _arm_idle(self):
        t = threading.Timer(self._idle_s(), self._idle_check)
        t.daemon = True
        with self.swap:
            if self.timer is not None:
                self.timer.cancel()
            self.timer = t
        t.start()

    def _idle_check(self):
        with self.lock:
            if self.clock() - self.used >= self._idle_s() - 1:
                self._stop()

    def _stop(self, only=None):
        """Lets go of the worker (of `only`, when that is still the one) without waiting for it to end."""
        with self.swap:
            p = self.proc
            if p is None or (only is not None and p is not only):
                return
            self.proc, self.ready = None, False
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None
        if p.poll() is None:
            p.terminate()
        threading.Thread(target=self._reap, args=(p,), name='stt-reap', daemon=True).start()

    @staticmethod
    def _reap(p):
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        for pipe in (p.stdin, p.stdout):
            try:
                pipe.close()
            except OSError:
                pass

    def wake(self):
        """Loads the model for a clip that is still being recorded; the one that comes meanwhile waits for it."""
        with self.lock:
            if self._ensure_worker()[0] is not None:
                self.used = self.clock()
                self._arm_idle()

    def release(self):
        """Free RAM (e.g. a game has started). Called from the GTK main loop: a clip being worked on is dropped."""
        self._stop()

    def close(self):
        self.closed = True
        self._stop()

    def transcribe(self, data, suffix='.wav'):
        """Raw audio bytes -> {'text': str, 'ms': int} or {'error': str}."""
        if not data or len(data) < 64:
            return {'error': 'nagranie jest puste'}
        if len(data) > AUDIO_MAX:
            return {'error': 'nagranie jest za duże'}
        ext = suffix if suffix in ('.wav', '.m4a', '.ogg', '.webm', '.mp3') else '.wav'
        tmp = os.path.join(_runtime_dir(self.env), f'wise-one-stt-{os.getpid()}-{time.time_ns()}{ext}')
        with self.lock:
            p, err = self._ensure_worker()
            if err:
                return {'error': err}
            try:
                write_bytes(tmp, data)
                doc = self._ask(p, REPLY_MAX, json.dumps({'path': tmp}))
            except OSError as e:
                self.used = self.clock()
                self._arm_idle()  # the worker is loaded all the same
                return {'error': f'błąd STT: {e}'}
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            if 'ok' not in doc:
                self._stop(p)
                return {'error': 'silnik STT nie odpowiedział'}
            self.used = self.clock()
            self._arm_idle()
        if not doc['ok']:
            return {'error': doc.get('error') or 'błąd transkrypcji'}
        return {'text': str(doc.get('text') or '').strip(), 'ms': int(doc.get('ms') or 0)}
