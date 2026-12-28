"""Local on-demand speech-to-text for Wise One (faster-whisper on CPU int8).

Pure logic, no GTK. Starts a lightweight worker subprocess on the first audio clip, keeps the model warm
in RAM for `stt_idle_min` minutes so follow-up voice turns finish in ~2-4 s, and stops the worker when idle
or during games so RAM returns to 0 MB. Audio bytes live only in a private 0600 temp file during decoding
and are unlinked right away.
"""
import json
import os
import subprocess
import threading
import time

from .private import write_bytes

DEFAULT_PYTHON = '/mnt/nvme/ai/stt-venv/bin/python3'
DEFAULT_MODELS = '/mnt/nvme/ai/stt-models'
DEFAULT_PROMPT = (
    'Wise One, Vikunja, Genesis, T3 Code, Piwnica, Home Assistant, Sonnet, Opus, Neon, Proxmox, Luneta, Forgejo.'
)
AUDIO_MAX = 4 * 1024 * 1024  # 4 MiB (~2 min of 16 kHz mono WAV)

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
        segs, _ = m.transcribe(req['path'], language='pl', vad_filter=True, initial_prompt=prompt)
        text = ' '.join(s.text.strip() for s in segs).strip()
        if not text:
            segs, _ = m.transcribe(req['path'], language='pl', vad_filter=False, initial_prompt=prompt)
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
        self.lock = threading.Lock()
        self.proc = None
        self.used = 0.0
        self.timer = None
        self.closed = False

    def _python(self):
        cfg = os.path.expanduser(str(self.sec.get('stt_python') or DEFAULT_PYTHON))
        return cfg if os.path.isfile(cfg) and os.access(cfg, os.X_OK) else None

    def _models_dir(self):
        return os.path.expanduser(str(self.sec.get('stt_models_dir') or DEFAULT_MODELS))

    def available(self):
        return bool(self.sec.get('stt', True)) and self._python() is not None and os.path.isdir(self._models_dir())

    def _ensure_worker(self):
        if self.proc is not None and self.proc.poll() is None:
            return None
        py = self._python()
        if not py:
            return 'brak środowiska STT na tym komputerze'
        env = dict(self.env, HF_HOME=self._models_dir(), OMP_NUM_THREADS=str(int(self.sec.get('stt_threads', 8))))
        model = str(self.sec.get('stt_model') or 'medium')
        threads = str(int(self.sec.get('stt_threads', 8)))
        prompt = str(self.sec.get('stt_prompt') or DEFAULT_PROMPT)
        try:
            p = self.popen([py, '-u', '-c', _WORKER_CODE, model, threads, prompt],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, env=env, start_new_session=True)
        except OSError as e:
            return f'nie mogę uruchomić STT: {e}'
        line = p.stdout.readline()
        try:
            doc = json.loads(line) if line else None
        except ValueError:
            doc = None
        if not isinstance(doc, dict) or not doc.get('ready'):
            err = ''
            try:
                p.terminate()
                err = (p.stderr.read() or '').strip()[-140:]
            except OSError:
                pass
            return f'silnik STT nie wstał: {err or "brak odpowiedzi"}'
        self.proc = p
        self.log(f'piwnica-dashboard: stt worker ready ({model})')
        return None

    def _arm_idle(self):
        if self.timer is not None:
            self.timer.cancel()
        idle_s = max(30.0, float(self.sec.get('stt_idle_min', 10)) * 60.0)
        t = threading.Timer(idle_s, self._idle_check)
        t.daemon = True
        t.start()
        self.timer = t

    def _idle_check(self):
        with self.lock:
            idle_s = max(30.0, float(self.sec.get('stt_idle_min', 10)) * 60.0)
            if self.proc is not None and self.clock() - self.used >= idle_s - 1:
                self._stop_locked()

    def _stop_locked(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        p, self.proc = self.proc, None
        if p is None or p.poll() is not None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        p.terminate()
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()

    def release(self):
        """Free RAM (e.g. a game has started)."""
        with self.lock:
            self._stop_locked()

    def close(self):
        self.closed = True
        self.release()

    def transcribe(self, data, suffix='.wav'):
        """Raw audio bytes -> {'text': str, 'ms': int} or {'error': str}."""
        if not data or len(data) < 64:
            return {'error': 'nagranie jest puste'}
        if len(data) > AUDIO_MAX:
            return {'error': 'nagranie jest za duże'}
        ext = suffix if suffix in ('.wav', '.m4a', '.ogg', '.webm', '.mp3') else '.wav'
        tmp = os.path.join(_runtime_dir(self.env), f'wise-one-stt-{os.getpid()}-{time.time_ns()}{ext}')
        with self.lock:
            if self.closed:
                return {'error': 'STT zamyka się'}
            err = self._ensure_worker()
            if err:
                return {'error': err}
            try:
                write_bytes(tmp, data)
                self.proc.stdin.write(json.dumps({'path': tmp}) + '\n')
                self.proc.stdin.flush()
                line = self.proc.stdout.readline()
            except OSError as e:
                self._stop_locked()
                return {'error': f'błąd STT: {e}'}
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            self.used = self.clock()
            self._arm_idle()
        try:
            doc = json.loads(line) if line else None
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            with self.lock:
                self._stop_locked()
            return {'error': 'niepoprawna odpowiedź STT'}
        if not doc.get('ok'):
            return {'error': doc.get('error') or 'błąd transkrypcji'}
        return {'text': str(doc.get('text') or '').strip(), 'ms': int(doc.get('ms') or 0)}
