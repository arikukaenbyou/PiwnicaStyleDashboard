"""Wise One asks: what waits for the owner in T3 Code, which Vikunja due dates are near or past, a jam in
the CI queue, and which task to hand to an agent, when and on which model (Sonnet by default, Opus for a hard one).

Pure logic, no GTK: app.py feeds it the collectors' results (collect/t3code.py, collect/vikunja.py, the
Claude limits) and shows the question step() returns in the character's speech bubble (mascot.py);
a click comes back through answer(). One question at a time, with a pause between two of them and
none in the quiet hours. What concerns the project in hand comes first, and a short sentence says
what she noticed (context.py; `context = false` in [wise_one] turns both off).

Asked about a task, the owner picks a time; at that time a T3 Code thread is started for it (`t3 thread
start`, in a new worktree) with the model triage.py chose, unless the week's limit for that model is
nearly used up -- then Wise One asks again. The thread claims the task in Vikunja itself.

She also answers: what the owner writes to her (`piwnica-dashboard talk`) comes in through said(), stands
in the bubble while talk.py asks `claude -p` in a thread, and is replaced by her answer. That is the
owner's own doing, so it shows at once: in the quiet hours, during a game, in front of a question.

Asked to do something, she does or proposes it under her answer (actions.py). The small things named in
[wise_one] auto_actions (a light, a reminder, a new task, a Genesis note, ringing the lost phone) are done at
once, with "Cofnij" where there is a way back; an empty list makes all of them wait. The rest (a thread, a
reply to one, closing a task, a build again) waits for "Tak"; "Nie", three minutes of silence or the next
sentence let it go. A thread for an order is a start like the
others (_schedule, _start_due, launch), and a reminder shows at its time whatever goes on -- the quiet
hours, a game -- and stays until it is clicked.

State (snoozes, answers, triage verdicts, scheduled starts, reminders) lives in
$XDG_STATE_HOME/piwnica-dashboard/wise-one.json, so a restart forgets nothing.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time

from . import actions, config as config_mod, context, rhythm
from . import triage as triage_mod
from .collect import builds, findphone, genesis, home, vikunja
from .when import at_clock, fmt_when, slot_time

FOREVER = 4102444800  # 2100-01-01: "do not ask about this again" (until its signature changes)
T3_TEXT = {
    'question': ('Decyzja w T3', 'W „{project}” wątek „{title}” czeka na Twoją odpowiedź.'),
    'plan': ('Plan do akceptacji', '„{title}” ({project}) ma gotowy plan. Akceptujesz?'),
    'failed': ('Coś padło', 'Wątek „{title}” ({project}) skończył się błędem.'),
    'finished': ('Wątek skończył', '„{title}” ({project}) skończył pracę. Zerkniesz?'),
}
T3_SAY = {  # short spoken form: only the project and what kind of question, without window or thread clutter
    'question': 'Projekt {project}: czeka na Twoją odpowiedź.',
    'plan': 'Projekt {project}: plan do akceptacji.',
    'failed': 'Projekt {project}: wątek skończył się błędem.',
    'finished': 'Projekt {project}: wątek skończył pracę.',
}
MAX_REMINDERS = 100
QUEUE_OLD, NO_RUNNER = 300, 300  # s: older than this the CI queue proves nothing; a runner may be away this long (a restart)
CHANGED_FOR = 1500  # s: longer than it takes the list of open tasks to come round again
UNDO = {'find_phone': 'Ucisz'}
DOING = {'light': 'Przełączam światło…', 'task': 'Dodaję do Vikunji…', 'genesis_note': 'Zapisuję w Genesis…', 'find_phone': 'Dzwonię…'}
PHONE_EVERY, PHONE_SEEN = 20 * 60, 3600  # s: the phone looks about every 15 min; one that talks to her may have last looked this long ago
PHONE_ASKS = ('question', 'plan', 'failed')  # threads the phone is told of; a finished one can wait for the desktop
PHONE_WAITED, PHONE_THREADS = 300, 8  # s a thread waits before the phone hears of it; how many at most
PROPOSAL_SHOW = 900  # s a proposal waits for its click, as long as on the phone
NO_TRACE = ' Tego wyniku nie udało się zapisać w dzienniku.'
DEFAULT_MODELS = {
    'sonnet': {'provider': 'claudeAgent', 'model': 'claude-sonnet-5-6', 'effort': 'medium', 'label': 'Sonnet 5.6'},
    'opus': {'provider': 'claudeAgent', 'model': 'claude-opus-5-6', 'effort': 'high', 'label': 'Opus 5.6'},
    'neon': {'provider': 'antigravity', 'model': 'gemini-4-neon', 'option': 'thought_level=high', 'label': 'Gemini 4 Neon'},
}


def state_path(env=os.environ):
    base = env.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state')
    return os.path.join(base, 'piwnica-dashboard', 'wise-one.json')


def ask_path(env=os.environ):
    """Where `piwnica-dashboard wise-one --ask-test` leaves a test question for the running dashboard."""
    base = env.get('XDG_RUNTIME_DIR') or f'/tmp/piwnica-dashboard-{os.getuid()}'
    return os.path.join(base, 'piwnica-dashboard', 'wise-one-ask')


def request_test(text, path=None):
    """`wise-one --ask-test`: the running dashboard shows this text as a question."""
    path = path or ask_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(tmp, path)


def take_test(path):
    """The pending test question's text (and gone from disk), or None. One stat when there is none."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read().strip()
    except OSError:
        return None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return text or 'Test dymka'


def in_quiet(now, quiet):
    """[from_hour, to_hour] of the night (e.g. [23, 8]); [] or equal hours = never quiet."""
    try:
        a, b = (int(v) for v in quiet)
    except (TypeError, ValueError):
        return False
    h = time.localtime(now).tm_hour
    return (a <= h < b) if a < b else (h >= a or h < b) if a > b else False


def limit_pct(limits, model):
    """Highest weekly use (%) that counts for the model among the plan limits, None when unknown."""
    if model == 'gemini':
        pcts = [float(lim.get('pct') or 0) for lim in limits or ()
                if lim.get('pool') == 'gemini' and 'week' in str(lim.get('label') or '').lower()]
        return max(pcts) if pcts else None
    own = f'week {model}'  # the scoped week carries the version: 'week sonnet-5-6'
    pcts = [float(lim.get('pct') or 0) for lim in limits or ()
            if (lim.get('group') or 'Claude') == 'Claude'
            and (lim.get('label') == 'week' or str(lim.get('label') or '').startswith(own))]
    return max(pcts) if pcts else None


def base_ref(path, run=subprocess.run):
    """What a new worktree starts from: origin's default branch (origin/main), else the checked-out branch."""
    for args in (['rev-parse', '--abbrev-ref', 'origin/HEAD'], ['rev-parse', '--abbrev-ref', 'HEAD']):
        try:
            p = run(['git', '-C', path, *args], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        ref = p.stdout.strip()
        if p.returncode == 0 and ref and ref != 'HEAD':
            return ref
    return 'main'


def named(s):
    """'#943 „Panel now”' for a Vikunja task to start, '„Popraw README”' for an order of the owner's (its id,
    'polecenie-…', only names the branch)."""
    return f'„{s["title"]}”' if s.get('order') else f'#{s["id"]} „{s["title"]}”'


def order_brief(task, model_label):
    return (f'{task["title"]}\n\n'
            f'Polecenie właściciela, przekazane przez Wise One z dashboardu i przez niego zatwierdzone '
            f'(repo {task.get("repo") or "?"}, {model_label}):\n\n{task["order"]}\n\n'
            f'1. Krótki plan, potem wykonanie w tym worktree (gałąź wise-one/{task["id"]}). Przy większej pracy '
            f'zgłoś się przez `genesis session set`, gdy to polecenie jest na tym komputerze.\n'
            f'2. Pełne testy repo, commit po polsku. Bez pusha, PR i zmian na zewnątrz bez „go” właściciela.\n'
            f'3. Na koniec krótki raport tutaj.\n')


def brief(task, model_label, reason):
    if task.get('order'):
        return order_brief(task, model_label)
    tid = task['id']
    return (f'Zadanie Vikunji #{tid}: {task["title"]}\n'
            f'Repo: {task.get("repo") or "?"}. Odpalone przez Wise One z dashboardu: {model_label}'
            f'{" (" + reason + ")" if reason else ""}.\n\n'
            f'1. Przeczytaj zadanie (skill vikunja: `vikunja.py get {tid}`) i zajmij je według zasad: komentarz '
            f'„biorę: …” i `genesis session set`.\n'
            f'2. Krótki plan, potem wykonanie w tym worktree (gałąź wise-one/{tid}).\n'
            f'3. Pełne testy repo, commit po polsku. Bez pusha, PR i zmian na zewnątrz bez „go” właściciela.\n'
            f'4. Na koniec komentarz z wynikiem w zadaniu i krótki raport tutaj.\n')


def start_command(t3, task, spec, base):
    title = task['title'] if task.get('order') else f'#{task["id"]} {task["title"]}'
    opt = spec.get('option') or f'effort={spec.get("effort", "medium")}'
    return [t3, 'thread', 'start', task['path'], '-', '--title', title[:120],
            '--provider', spec['provider'], '--model', spec['model'], '--option', opt,
            '--worktree', base, '--branch', f'wise-one/{task["id"]}', '--json']


def thread_id(stdout):
    """Thread id from `t3 thread start --json` (or its plain output)."""
    try:
        doc = json.loads(stdout)
        if isinstance(doc, dict):
            for k in ('threadId', 'id'):
                if doc.get(k):
                    return str(doc[k])
            if isinstance(doc.get('thread'), dict):
                return str(doc['thread'].get('threadId') or doc['thread'].get('id') or '') or None
    except ValueError:
        pass
    m = re.search(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', stdout or '')
    return m.group(0) if m else None


def launch(task, spec, reason, t3='t3', run=subprocess.run):
    """Starts the T3 Code thread for a task or an order. {'thread': id} or {'error': why}."""
    exe = triage_mod.program(t3)
    if not exe:
        return {'error': 't3 not found'}
    if not task.get('path') or not os.path.isdir(task['path']):
        return {'error': f'no repo at {task.get("path")}'}
    cmd = start_command(exe, task, spec, base_ref(task['path'], run=run))
    try:
        p = run(cmd, input=brief(task, spec.get('label') or spec['model'], reason), capture_output=True, text=True,
                timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return dict({'error': f'{type(e).__name__}: {e}'[:160]},
                    **({'unsure': True} if isinstance(e, subprocess.TimeoutExpired) else {}))
    tid = thread_id(p.stdout) if p.returncode == 0 else None
    if not tid:
        return dict({'error': f't3 exit {p.returncode}: {(p.stderr or p.stdout or "").strip()[-140:]}'},
                    **({'unsure': True} if p.returncode == 0 else {}))  # it went well and did not say which thread
    return {'thread': tid}


def send_thread(tid, message, t3='t3', run=subprocess.run):
    """Sends a message to an existing T3 Code thread (`t3 thread send <tid> - --json`). {'ok': True} or {'error': why}."""
    exe = triage_mod.program(t3)
    if not exe:
        return {'error': 't3 not found'}
    if not isinstance(tid, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:%-]{0,119}', tid):
        return {'error': 'nieprawidłowe id wątku T3'}
    try:
        p = run([exe, 'thread', 'send', tid, '-', '--json'], input=str(message or ''), capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {'error': 'brak odpowiedzi w 30 s', 'unsure': True}
    except (OSError, subprocess.SubprocessError) as e:
        return {'error': f'{type(e).__name__}: {e}'[:160]}
    if p.returncode != 0:
        return {'error': f't3 exit {p.returncode}: {(p.stderr or p.stdout or "").strip()[-140:]}'}
    return {'ok': True, 'thread': tid}


def in_thread(fn):
    threading.Thread(target=fn, daemon=True).start()


class WiseOne:
    """Decides what Wise One asks next and what an answer does."""

    def __init__(self, sec, path=None, clock=time.time, log=print, spawn=in_thread, triager=None, launcher=None,
                 front=context.front_app, talker=None, tasker=None, journal=None, lights=None, gen=None,
                 task_closer=None, thread_sender=None, build_rerunner=None, config_path=None, phone_ringer=None):
        self.sec = sec or {}
        self.path = path or state_path()
        self.config_path = config_path
        self.clock, self.log, self.spawn = clock, log, spawn
        self.triager = triager or (lambda task: triage_mod.triage(task, claude=self.sec.get('claude', 'claude'),
                                                                  model=self.sec.get('triage_model', 'claude-sonnet-5-6')))
        self.launcher = launcher or (lambda task, spec, reason: launch(task, spec, reason, t3=self.sec.get('t3', 't3')))
        self.talker = talker  # (what the owner said, now) -> {'text', 'mood', 'error'} (talk.Talker.answer); None = off
        self.tasker = tasker or (lambda a: vikunja.create_task(
            self.sec.get('vikunja_url'), vikunja.read_token(self.sec.get('token_file')), a['project_id'], a['text'],
            '\n'.join(x for x in (a['more'], f'Dodane przez Wise One z pulpitu, {time.strftime("%Y-%m-%d %H:%M")}.') if x)))
        self.task_closer = task_closer or (lambda tid, done=True: vikunja.close_task(
            self.sec.get('vikunja_url'), vikunja.read_token(self.sec.get('token_file')), tid, done=done))
        self.thread_sender = thread_sender or (lambda tid, text: send_thread(tid, text, t3=self.sec.get('t3', 't3')))
        self.build_rerunner = build_rerunner or (lambda full_name, run_id: builds.rerun_build(
            self.sec.get('forgejo_url') or 'https://git.ariku.pl',
            builds.read_token(self.sec.get('forgejo_token_file') or '~/.config/piwnica-dashboard/forgejo.token'),
            full_name, run_id))
        self.phone_ringer = phone_ringer or (lambda stop=False: findphone.ring(self.sec, stop=stop))
        self.lights = lights or home.Lights.from_config(self.sec)  # None = no Home Assistant
        self.genesis = gen if gen is not None else (
            genesis.Genesis(self.sec['genesis']) if self.sec.get('genesis') else None)
        self.journal = journal or actions.Journal(os.path.join(os.path.dirname(self.path), 'wise-one-actions.jsonl'))
        self.talking = None  # what the owner said, while the answer is on its way
        self.heard = []  # said meanwhile, oldest first
        self.talk_seq = 0
        self.on_change = None  # called from the answering thread when the bubble has something new
        self.models = {k: dict(DEFAULT_MODELS[k], **(self.sec.get('models') or {}).get(k, {})) for k in DEFAULT_MODELS}
        self.lock = threading.RLock()
        self.t3, self.vik, self.limits, self.game, self.watching, self.panels = {}, {}, [], False, False, {}
        self.front = front if self.sec.get('context', True) else None
        self.changed = {}  # task id -> (title, or None when closed; when), until the list of open tasks knows it too
        self.current = None  # the question on screen
        self.shown_at = 0.0
        self.triaging = None
        self.error = None
        self.seq = 0
        self.mtime = None
        self.launching = set()  # ids being started right now by this process
        self.phone_rings_at = None  # when the phone last took the reminders and could ring with them
        self.st = self._load()

    # -- state ---------------------------------------------------------------------------------
    def _blank(self):
        return {'quiet': {}, 'triage': {}, 'triage_day': ['', 0], 'scheduled': [], 'launched': [], 'notes': [],
                'reminders': [], 'rhythm': {}, 'jam': {}, 'last_answer': 0.0, 'last_propose': 0.0}

    def _load(self):
        st = self._blank()
        try:
            self.mtime = os.path.getmtime(self.path)  # before reading: a write in between is seen next time
            with open(self.path, encoding='utf-8') as f:
                doc = json.load(f)
            if isinstance(doc, dict):
                st.update({k: v for k, v in doc.items() if k in st and isinstance(v, type(st[k]))})
        except (OSError, ValueError):
            pass
        for s in st['scheduled']:
            if s['id'] in self.launching:  # the CLI rewrote the file meanwhile: this start is still under way
                s['starting'] = True
                s.pop('ask', None)
            elif s.pop('starting', None):  # the dashboard stopped while starting it: it may or may not run
                s['ask'] = True
                s.pop('go', None)
        return st

    def save(self):
        """True when the state is on disk; a full disk is an error in status(), not an exception."""
        with self.lock:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                tmp = f'{self.path}.{os.getpid()}.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(self.st, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
                self.mtime = os.path.getmtime(self.path)
            except OSError as e:
                self.error = f'state: {type(e).__name__}: {e}'[:160]
                return False
            return True

    def reload_if_changed(self):
        """The other process (the CLI or the dashboard) changed the file: take its version."""
        try:
            m = os.path.getmtime(self.path)
        except OSError:
            return
        if m != self.mtime:
            with self.lock:
                self.st = self._load()

    def quiet(self, key, sig, now):
        """This question is snoozed or answered (for this signature: a new run, a new due date asks again)."""
        q = self.st['quiet'].get(key)
        return bool(q) and q.get('sig') == sig and q.get('until', 0) > now

    def put_off(self, key, sig, now):
        """The owner himself put this question off or skipped it. It may also be quiet because nobody answered, it was
        opened, or triage found the task not ready: he has not decided anything about it then."""
        if not self.quiet(key, sig, now):
            return False
        q = self.st['quiet'][key]
        if 'put_off' in q:
            return bool(q['put_off'])
        return key.startswith('due:') and q['until'] == FOREVER  # written before the reason was: only a skip did that

    def _settled(self, key, sig, now):
        """The owner put it off or opened it. Quiet because nobody answered the bubble is another thing: he is away
        from the desk, which is when the phone matters."""
        return self.put_off(key, sig, now) or (self.quiet(key, sig, now) and self.st['quiet'][key]['until'] == FOREVER)

    def told_tasks(self, now, dues=8, candidates=6):
        """([(task with a date, put off?)], [(task for an agent, put off?)]) she knows of in a conversation: what the
        owner put off or skipped in the bubble comes last."""
        with self.lock:
            vik = self.vik or {}
            due = [(d, self.put_off(f'due:{d["id"]}', d['due'], now)) for d in vik.get('due') or ()]
            cands = [(c, self.put_off(f'task:{c["id"]}', c.get('updated'), now)) for c in vik.get('candidates') or ()]
        return sorted(due, key=lambda x: x[1])[:dues], sorted(cands, key=lambda x: x[1])[:candidates]

    def hush(self, key, sig, until, put_off=False):
        """Not asked again until then. `put_off`: because the owner said so."""
        self.st['quiet'][key] = {'sig': sig, 'until': until, 'set': self.clock(), 'put_off': put_off}

    def prune(self, now):
        """Old entries out of the state file (answered long ago, launched more than a week ago)."""
        self.st['quiet'] = {k: v for k, v in self.st['quiet'].items()
                            if v.get('until', 0) > now and v.get('set', now) > now - 60 * 86400}
        self.st['launched'] = [x for x in self.st['launched'] if x.get('at', 0) > now - 7 * 86400][-50:]
        self.st['notes'] = self.st['notes'][-10:]

    # -- input -----------------------------------------------------------------------------------
    def feed(self, t3=None, vik=None, limits=None, game=False, watching=False, panels=None):
        self.game, self.watching = game, watching
        if t3 is not None:
            self.t3 = t3
        if vik is not None:
            self.vik = vik
        if limits is not None:
            self.limits = limits
        if panels is not None:
            self.panels = panels

    # -- questions ---------------------------------------------------------------------------------
    def _q(self, key, sig, kind, head, text, choices, **extra):
        self.seq += 1
        return dict(extra, id=f'{key}#{self.seq}', key=key, sig=sig, kind=kind, head=head, text=text,
                    choices=[list(c) for c in choices])

    def _note_question(self, now):
        """A message the owner should see once (a thread started, a start failed)."""
        for n in self.st['notes']:
            if not n.get('seen'):
                choices = [('open', 'Otwórz'), ('ok', 'OK')] if n.get('link') else [('ok', 'OK')]
                return self._q(f'note:{n["at"]}', n['at'], 'note', n['head'], n['text'], choices, link=n.get('link'))
        return None

    def _launch_question(self, now):
        """A scheduled start whose time has come and that needs the owner first (late, or the limit)."""
        gate = float(self.sec.get('limit_gate', 90))
        late = float(self.sec.get('late_minutes', 20)) * 60
        for s in self.st['scheduled']:
            if s['at'] > now or s.get('go'):
                continue
            key, label = f'start:{s["id"]}', self.models[s['model']]['label']
            if self.quiet(key, s['at'], now):
                continue
            pct = limit_pct(self.limits, s['model'])
            proj = s.get('repo') or 'T3'
            if pct is not None and pct >= gate:
                other = 'sonnet' if s['model'] == 'opus' else None
                choices = [('go', 'Odpal mimo to')] + ([('sonnet', 'Na Sonnecie')] if other else []) + \
                          [('tomorrow', 'Jutro'), ('cancel', 'Anuluj')]
                return self._q(key, s['at'], 'start', 'Limit prawie zużyty',
                               f'Pora na {named(s)} ({label}), ale tydzień jest zużyty w {pct:.0f}%.',
                               choices, task=s['id'],
                               say=f'Projekt {proj}: pora na start, ale limit tygodnia jest na {pct:.0f} procent.')
            if s.get('ask'):
                return self._q(key, s['at'], 'start', 'Start przerwany',
                               f'Odpalałam {named(s)} ({label}), gdy dashboard się zamknął. '
                               'Sprawdź w T3, czy wątek jest. Odpalić jeszcze raz?',
                               [('go', 'Odpal'), ('cancel', 'Anuluj')], task=s['id'],
                               say=f'Projekt {proj}: przerwany start, odpalić jeszcze raz?')
            if now - s['at'] > late:
                return self._q(key, s['at'], 'start', 'Spóźniony start',
                               f'Miałam odpalić {named(s)} ({label}) {fmt_when(s["at"], now)}. Teraz?',
                               [('go', 'Odpal'), ('tomorrow', 'Jutro'), ('cancel', 'Anuluj')], task=s['id'],
                               say=f'Projekt {proj}: spóźniony start, odpalić teraz?')
        return None

    def _queue(self, now):
        """The CI jobs waiting for a runner, longest first, or None while that is not known."""
        b = (self.panels or {}).get('builds') or {}
        if not isinstance(b.get('queue'), list) or b.get('error') or not 0 <= (b.get('age') or 0) < QUEUE_OLD:
            return None
        return [q for q in b['queue'] if q['status'] == 'waiting']

    def _watch_queue(self, now):
        """Keeps when the jam in the CI queue began ({'slow', 'stuck'} -> time), so that it is told of once. A slow one
        is over when nothing has waited half as long any more: with one job after another just over the limit it
        is still the same jam."""
        jobs, limit = self._queue(now), float(self.sec.get('queue_wait_min', 20)) * 60
        if jobs is None:
            return
        jam, longest = dict(self.st['jam']), max((now - q['since'] for q in jobs), default=0)
        for what, on, off in (('slow', longest >= limit, longest < limit / 2),
                              ('stuck', any(q.get('stuck') and now - q['since'] >= NO_RUNNER for q in jobs),
                               not any(q.get('stuck') for q in jobs))):
            if off or limit <= 0:
                jam.pop(what, None)
            elif on:
                jam.setdefault(what, now)
        if jam != self.st['jam']:
            self.st['jam'] = jam
            self.save()

    def _queue_question(self, now):
        jobs = self._queue(now)
        for what in ('stuck', 'slow') if jobs else ():
            sig, key = self.st['jam'].get(what), f'queue:{what}'
            if sig is None or self.quiet(key, sig, now):
                continue
            q = next((q for q in jobs if what == 'slow' or q.get('stuck')), None)
            if q is None:
                continue
            name = f'{q["repo"]} „{q["job"]}”' + (f' ({q["ref"]})' if q.get('ref') else '')
            mins = int((now - q['since']) // 60)
            if what == 'stuck':
                head = 'Brak runnera'
                text = f'{name} czeka na runner „{"+".join(q["runs_on"])}”, a żaden działający go nie weźmie.'
                say = f'Projekt {q["repo"]}: zadanie w Forgejo nie ma runnera.'
            else:
                head = 'Zator w Forgejo'
                text = (f'W kolejce {rhythm._form(len(jobs), "czeka", "czekają", "czeka")} '
                        f'{rhythm._plural(len(jobs), "zadanie", "zadania", "zadań")}. Najdłużej {name}: {mins} min.')
                say = f'Zator w Forgejo: najdłużej czeka {q["repo"]}, {rhythm._plural(mins, "minutę", "minuty", "minut")}.'
            return self._q(key, sig, 'queue', head, text, ([('open', 'Otwórz')] if q.get('link') else []) + [
                ('later', 'Za godzinę'), ('skip', 'Pomiń')], link=q.get('link'), say=say, what=what)
        return None

    def _reminder(self, now):
        """The reminder whose time has come, as the question on screen: in place of one of hers, never of a
        conversation (it waits those few minutes; a proposal that stands longer gives way)."""
        q = self.current
        if q is not None and (q['kind'] == 'remind' or q['kind'] == 'talk' and (
                not q.get('action') or now - self.shown_at <= self._talk_show())):
            return None
        due = min((m for m in self.st['reminders'] if m['at'] <= now), key=lambda m: m['at'], default=None)
        if due is None:
            return None
        self._let_go('expired', now)
        late = f'Miałam przypomnieć {fmt_when(due["at"], now)}:\n' if now - due['at'] > actions.LATE else ''
        self.current, self.shown_at = self._q(f'remind:{due["id"]}', due['at'], 'remind', 'Przypomnienie', late + due['text'], [
            ('ok', 'OK'), ('in:600', 'Za 10 minut'), ('in:3600', 'Za godzinę')], remind=due['id']), now
        return self.current

    # -- the phone rings with the same reminders (phone.py, /wise-one/waiting) -------------------
    def phone_rings(self, now, at=None, there=False):
        """The phone fetches the reminders and will ring. One set here (not `there`, on the phone, which looks again at
        once) for the time `at` reaches it only with its next look, so the last one must not be overdue."""
        if self.phone_rings_at is None or now - self.phone_rings_at > (PHONE_SEEN if there else PHONE_EVERY):
            return False
        return there or at is None or at - now >= PHONE_EVERY

    def _remind_where(self, at, now, there=False):
        return 'na pulpicie i w telefonie' if self.phone_rings(now, at, there) else 'na pulpicie'

    def from_phone(self, answers, now):
        """What the owner answered on the phone to the reminders that rang there: [{'id', 'at', 'again'}], `at` the
        time it rang for, `again` when to come back with it (None: done). One moved or answered here meanwhile stays
        as it is. False when it cannot be written down."""
        with self.lock:
            self.reload_if_changed()
            old, new = self.st['reminders'], []
            said = {a['id']: a for a in answers}
            for m in old:
                a = said.get(m['id'])
                if a is None or abs(m['at'] - a['at']) >= 1:
                    new.append(m)
                elif a['again'] is not None:
                    new.append(dict(m, at=a['again']))
            if new == old:
                return True
            self.st['reminders'] = new
            if not self.save():
                self.st['reminders'] = old
                return False
            return True

    def for_phone(self, now):
        """(reminders, T3 threads that have waited a while for the owner's answer, or None when T3 Code cannot be read)."""
        with self.lock:
            self.reload_if_changed()
            reminders = [{'id': m['id'], 'text': m['text'], 'at': int(m['at'])}
                         for m in sorted(self.st['reminders'], key=lambda m: m['at'])]
            t3 = self.t3 or {}
            if not t3 or t3.get('error'):
                return reminders, None
            kinds = [k for k in self.sec.get('t3_ask') or PHONE_ASKS if k in PHONE_ASKS]
            threads = [{'id': it['id'], 'run': str(it.get('run') or ''), 'kind': it['kind'], 'title': str(it.get('title') or '?')[:120],
                        'project': str(it.get('project') or 'T3')[:60], 'link': it.get('link') or '', 'at': int(it.get('at') or 0)}
                       for it in t3.get('items') or ()
                       if it['kind'] in kinds and now - (it.get('at') or 0) >= PHONE_WAITED
                       and not self._settled(f't3:{it["id"]}', it.get('run'), now)]
            return reminders, threads[:PHONE_THREADS]

    def _here(self, path, name=None):
        return self.front is not None and context.same_project((self.t3 or {}).get('here'), path, name)

    def _in_context(self, q):
        """The question with the sentence on what the owner is doing (only now is the X server asked)."""
        if self.front is not None and q['kind'] in ('t3', 'due', 'task'):
            t3 = self.t3 or {}
            say = context.sentence(q['kind'], q.pop('same', False), t3.get('here'), t3.get('working') or 0,
                                   None if self.game else self.front(), self.game)
            q['text'] = f'{say} {q["text"]}' if say else q['text']
        return q

    def _rhythm_question(self, now):
        """Morning plan and evening wrap-up, once each a day: until the owner clicks it, it comes back like any
        question (also after a restart). Not before the sources had their first look: that would be a plan of
        nothing."""
        due = rhythm.due_part(now, self.sec, self.st['rhythm'])
        if due is None or not (self.t3 or self.vik or self.panels):
            return None
        part, day = due
        if any((src or {}).get('error') == 'connecting…' for src in (self.t3, self.vik)) or rhythm.loading(self.panels):
            return None
        if self.quiet(f'daily:{part}:{day}', day, now):
            return None
        vik = dict(self.vik or {})  # what the owner put off past this day is only counted
        midnight = at_clock(now, 0, 0, 1)
        vik['due'] = [d for d in vik.get('due') or () if not self.put_off(f'due:{d.get("id")}', d.get('due'), midnight)]
        vik['put_off'] = len((self.vik or {}).get('due') or ()) - len(vik['due'])
        doc = rhythm.build(part, now, t3=self.t3, vik=vik, panels=self.panels,
                           reminders=self.st['reminders'], launched=self.st['launched'])
        choices = ([('reply', 'Porozmawiaj')] if self.talker is not None else []) + [('ok', 'OK')]
        return self._q(f'daily:{part}:{day}', day, 'daily', doc['head'], doc['text'], choices,
                       say=doc['say'], mood=doc['mood'], part=part)

    def _t3_question(self, now):
        kinds = self.sec.get('t3_ask') or list(T3_TEXT)
        order = list(T3_TEXT)
        for it in sorted((self.t3 or {}).get('items') or (),
                         key=lambda it: (order.index(it['kind']), not self._here(it.get('path'), it['project']))):
            key = f't3:{it["id"]}'
            if it['kind'] not in kinds or self.quiet(key, it.get('run'), now):
                continue
            proj = it['project'] or 'T3'
            head, text = T3_TEXT[it['kind']]
            return self._q(key, it.get('run'), 't3', head, text.format(title=it['title'], project=proj),
                           [('open', 'Otwórz'), ('later', 'Za godzinę'), ('skip', 'Pomiń')], link=it.get('link'),
                           same=self._here(it.get('path'), it['project']), say=T3_SAY[it['kind']].format(project=proj))
        return None

    def _candidate(self, tid):
        return next((c for c in (self.vik or {}).get('candidates') or () if c['id'] == tid), None)

    def _due_question(self, now):
        for d in (self.vik or {}).get('due') or ():
            key = f'due:{d["id"]}'
            if self.quiet(key, d['due'], now) or any(s['id'] == d['id'] for s in self.st['scheduled']):
                continue
            when = fmt_when(d['due'], now)
            text = (f'#{d["id"]} „{d["title"]}”: termin minął {when}.' if d['overdue']
                    else f'#{d["id"]} „{d["title"]}”: termin {when}.')
            say = (f'Minął termin {when}: {d["title"]}.' if d['overdue']
                   else f'Zbliża się termin {when}: {d["title"]}.')
            choices = [('open', 'Otwórz')] + ([('plan', 'Daj agentowi')] if self._candidate(d['id']) else []) + \
                      [('tomorrow', 'Przypomnij jutro'), ('skip', 'Pomiń')]
            return self._q(key, d['due'], 'due', 'Termin minął' if d['overdue'] else 'Zbliża się termin', text, choices,
                           link=f'{self.sec.get("vikunja_url", "").rstrip("/")}/tasks/{d["id"]}', task=d['id'], say=say)
        return None

    def _verdict(self, c):
        v = self.st['triage'].get(str(c['id']))
        return v if v and v.get('updated') == c.get('updated') else None

    def _maybe_triage(self, c, now):
        """Starts the triage of a candidate in the background, at most triage_daily a day, one at a time."""
        if self.triaging is not None:
            return
        day = time.strftime('%Y-%m-%d', time.localtime(now))
        if self.st['triage_day'][0] != day:
            self.st['triage_day'] = [day, 0]
        if self.st['triage_day'][1] >= int(self.sec.get('triage_daily', 10)):
            return
        self.st['triage_day'][1] += 1
        self.triaging = c['id']

        def work():
            try:
                v = self.triager(c)
            except Exception as e:  # noqa: BLE001 -- a broken triage must not stop the questions
                v = dict(triage_mod.DEFAULT, error=f'{type(e).__name__}: {e}'[:120])
            with self.lock:
                self.st['triage'][str(c['id'])] = dict(v, updated=c.get('updated'), at=self.clock())
                self.triaging = None
                if v.get('error'):
                    self.error = f'triage #{c["id"]}: {v["error"]}'
                self.save()
            self.log(f'piwnica-dashboard: wise one triage #{c["id"]}: {v.get("model")} ready={v.get("ready")} '
                     f'{v.get("reason") or ""}')

        self.spawn(work)

    def _plan_question(self, c, v, now, model=None):
        model = model or v['model']
        label = self.models[model]['label']
        other = 'opus' if model == 'sonnet' else 'sonnet'
        slots = []
        for s in (self.sec.get('slots') or ['teraz', '20:00', 'jutro 9:00'])[:3]:
            t = slot_time(s, now)
            if t is not None:
                slots.append((f'at:{int(t)}', 'Teraz' if t <= now + 60 else fmt_when(t, now)))
        why = f' {v["reason"]}' if v.get('reason') and v['reason'] != 'bez oceny' else ''
        return self._q(f'task:{c["id"]}', c.get('updated'), 'task', 'Co robimy?',
                       f'#{c["id"]} „{c["title"]}” ({c["repo"]}): proponuję {label}.{why} Kiedy?',
                       slots + [(f'model:{other}', f'{self.models[other]["label"]} zamiast'), ('skip', 'Nie teraz')],
                       task=c['id'], model=model, same=self._here(c.get('path')),
                       say=f'Projekt {c["repo"]}: {c["title"]}. Zaczynamy?')

    def _propose_question(self, now):
        every = float(self.sec.get('propose_every_h', 3)) * 3600
        if now - self.st['last_propose'] < every:
            return None
        for c in sorted((self.vik or {}).get('candidates') or (),
                        key=lambda c: (-(c.get('priority') or 0), not self._here(c.get('path')))):
            key = f'task:{c["id"]}'
            if self.quiet(key, c.get('updated'), now) or any(s['id'] == c['id'] for s in self.st['scheduled']):
                continue
            v = self._verdict(c)
            if v is None:
                self._maybe_triage(c, now)
                return None  # ask once the verdict is in
            if not v.get('ready', True):
                self.hush(key, c.get('updated'), FOREVER)  # waits for the owner: not again until it changes
                continue
            return self._plan_question(c, v, now)
        return None

    def _still_valid(self, q, now):
        """The question on screen still stands (its thread still waits, its task is still open)."""
        if self.quiet(q['key'], q['sig'], now):
            return False
        if q['kind'] == 't3':
            return any(f't3:{it["id"]}' == q['key'] and it.get('run') == q['sig']
                       for it in (self.t3 or {}).get('items') or ())
        if q['kind'] == 'remind':
            return any(m['id'] == q['remind'] and m['at'] == q['sig'] for m in self.st['reminders'])
        if q['kind'] == 'due':
            return any(d['id'] == q.get('task') for d in (self.vik or {}).get('due') or ())
        if q['kind'] == 'queue':
            return self.st['jam'].get(q['what']) == q['sig']
        if q['kind'] == 'start':
            return any(s['id'] == q.get('task') and not s.get('go') for s in self.st['scheduled'])
        if q['kind'] == 'task':  # taken by a session meanwhile, or closed (a failed poll changes nothing)
            return self._candidate(q.get('task')) is not None or bool((self.vik or {}).get('error'))
        return True

    def resume(self, now=None):
        """Back from a game: the question on screen gets its full time again."""
        with self.lock:
            self.shown_at = self.clock() if now is None else now

    def owner_question(self, now=None):
        """What the owner asked for himself, while it stands, else None: a test question (`wise-one
        --ask-test`), a conversation or a reminder. During a game the others wait, these show anyway."""
        now = self.clock() if now is None else now
        with self.lock:
            self.reload_if_changed()
            q = self.current
            if q is not None and q['kind'] == 'talk':
                if self._talk_stands(q, now):
                    return self._reminder(now) or q
                self.current = None
            elif q is not None and q['kind'] == 'remind':
                if self._still_valid(q, now):
                    return q
                self.current = None
            q = self._reminder(now) or self.current
            if q is not None and q['kind'] == 'remind':
                return q
            if q is None or q['kind'] != 'test' or now - self.shown_at > float(self.sec.get('ask_timeout_min', 10)) * 60:
                return None
            return q

    def step(self, now=None):
        """The question to show now (the same dict while it stands), or None. Also starts what is due."""
        now = self.clock() if now is None else now
        with self.lock:
            self.reload_if_changed()
            self._start_due(now)
            self._watch_queue(now)
            q = self.current
            if q is not None:
                if q['kind'] == 'talk':
                    if self._talk_stands(q, now):
                        return self._reminder(now) or q
                    self.current = None
                elif not self._still_valid(q, now):
                    self.current = None
                elif q['kind'] not in ('note', 'remind') and self._reminder(now):
                    return self.current  # the question it took the place of comes back later
                elif (now - self.shown_at > float(self.sec.get('ask_timeout_min', 10)) * 60
                      and q['kind'] not in ('note', 'remind')):
                    self.hush(q['key'], q['sig'], now + 3600)  # unanswered: back in an hour, the others get a turn
                    self.current = None
                    self.save()
                else:
                    return q
            if self._reminder(now):  # asked for by the owner: no quiet hours and no pause for it
                return self.current
            if in_quiet(now, self.sec.get('quiet_hours', [23, 8])):
                return None
            if now - self.st['last_answer'] < float(self.sec.get('ask_every', 90)):
                return None
            for make in (self._note_question, self._launch_question, self._queue_question, self._rhythm_question,
                         self._t3_question, self._due_question, self._propose_question):
                q = make(now)
                if q is not None:
                    self.current, self.shown_at = self._in_context(q), now
                    return q
            return None

    def test(self, text, now=None):
        """A test question (`wise-one --ask-test`) now, in place of whatever is on screen."""
        now = self.clock() if now is None else now
        with self.lock:
            self._let_go('replaced', now)
            self.current = self._q('test', now, 'test', 'Test', text, [('ok', 'OK'), ('later', 'Później')])
            self.shown_at = now

    # -- talking -----------------------------------------------------------------------------------
    def said(self, text, now=None):
        """The owner wrote to her (`piwnica-dashboard talk`): the bubble shows the sentence while the answer
        is on its way, then the answer. One said meanwhile waits for its turn. False when talking is off."""
        now = self.clock() if now is None else now
        text = ' '.join(str(text).split())
        if not text or self.talker is None:
            return False
        with self.lock:
            if self.talking is not None:
                self.heard = (self.heard + [text])[-5:]
            else:
                self._think(text, now)
        return True

    def _talk_q(self, text, body, choices, now, head=None, **extra):
        """A bubble of the conversation; its head is what the owner said, unless one is given."""
        head = head or 'Ty: ' + (text if len(text) <= 160 else text[:159].rstrip() + '…')
        self.current, self.shown_at = self._q('talk', now, 'talk', head, body, choices, **extra), now

    def _think(self, text, now):
        """The sentence in the bubble and the answer asked for in a thread (talk.py: one `claude -p` call)."""
        self._let_go('replaced', now)
        self.talk_seq += 1
        seq = self.talk_seq
        self.talking = text
        self._talk_q(text, '…', [], now, wait=True)

        def work():
            try:
                if self.lights and 'light' in self._wanted():
                    self.lights.look()  # here, without the lock: Home Assistant may take its time
                r = self.talker(text, now)
            except Exception as e:  # noqa: BLE001 -- a broken answer must not stop the questions
                r = {'text': None, 'error': f'{type(e).__name__}: {e}'[:160]}
            with self.lock:
                if seq != self.talk_seq:  # given up on meanwhile (_talk_stands)
                    return
                t = self.clock()
                self.talking = None
                if self.heard:  # the owner went on: the answer is in her journal, the next one covers both
                    self._think(self.heard.pop(0), t)
                elif r.get('text'):  # note: what the answer changed in her memory (talk.memo), shown under it
                    self._answered(text, r, t)
                else:
                    self._talk_q(text, f'Nie mogę teraz odpowiedzieć: {r.get("error") or "brak odpowiedzi"}.',
                                 [('reply', 'Jeszcze raz'), ('ok', 'OK')], t, mood='worried')
            if self.on_change:
                self.on_change()

        self.spawn(work)

    def _talk_show(self):
        return float(self.sec.get('talk_show_min', 3)) * 60

    def _talk_stands(self, q, now):
        """Her answer stays for talk_show_min minutes, with a proposal under it for PROPOSAL_SHOW (then it is let go);
        the sentence she is thinking about, until the answer comes (a call that never returns is given up on
        a minute after its own time limit)."""
        if q.get('doing'):  # under way after a "Tak": what comes of it later is told by a note
            return now - self.shown_at <= 240
        if not q.get('wait'):
            show = max(self._talk_show(), PROPOSAL_SHOW) if q.get('action') else self._talk_show()
            if now - self.shown_at <= q.get('show', show):
                return True
            self._let_go('expired', now)
            return False
        if now - self.shown_at <= float(self.sec.get('talk_timeout', 90)) + 60:
            return True
        self.talk_seq += 1  # its answer, should it still come, is dropped
        self.talking, self.heard = None, []
        return False

    # -- doing what the owner asked for ----------------------------------------------------------------
    def _repos(self):
        """{name: path} of the repos an order can go to: the clones in repos_dir (not the worktrees beside
        them, which belong to a session) and the ones the config names."""
        extra = {str(k).lower() for k in self.sec.get('repos') or {}}
        index = vikunja.repo_index(self.sec.get('repos_dir'), self.sec.get('repos'), self.sec.get('skip_repos'))
        return {(k if k in extra else os.path.basename(p)): p for k, p in sorted(index.items())
                if k in extra or os.path.isdir(os.path.join(p, '.git'))}

    def _projects(self):
        return (self.vik or {}).get('projects') or {}

    def _tasks(self):
        """{id: title} of the open tasks, the ones with a date or for an agent first."""
        vik, now = self.vik or {}, self.clock()
        with self.lock:
            self.changed = {tid: v for tid, v in self.changed.items() if now - v[1] < CHANGED_FOR}
            changed = dict(self.changed)

        def closed_since(tid, at):
            """Closed here after that list was read: the list does not know it yet."""
            title, when = changed.get(tid, ('', 0))
            return title is None and when >= (at or 0)
        out = {row['id']: str(row.get('title') or '?') for row in [*(vik.get('due') or ()), *(vik.get('candidates') or ())]
               if isinstance(row, dict) and isinstance(row.get('id'), int) and not closed_since(row['id'], vik.get('at'))}
        for tid, title in (vik.get('open') or {}).items():
            if not closed_since(tid, vik.get('open_at')):
                out.setdefault(tid, str(title))
        for tid, (title, when) in changed.items():
            if title is not None and when >= (vik.get('open_at') or 0):
                out.setdefault(tid, title)
        return out

    def _task_changed(self, tid, title=None):
        """Remembers a task added (`title`) or closed here until the lists from Vikunja know it."""
        with self.lock:
            self.changed[tid] = (title, self.clock())

    def _threads(self):
        out = {}
        t3 = self.t3 or {}
        for row in list(t3.get('threads') or ()) + list(t3.get('items') or ()):
            if isinstance(row, dict) and row.get('id'):
                out.setdefault(str(row['id']), {'title': str(row.get('title') or '?'), 'project': str(row.get('project') or '')})
        return out

    def _builds(self):
        out = {}
        for b in ((self.panels or {}).get('builds') or {}).get('items') or ():
            if isinstance(b, dict) and b.get('repo') and isinstance(b.get('run_id'), int) and b['run_id'] > 0:
                out[str(b['repo'])] = b
        return out

    def _wanted(self):
        return [k for k in actions.KINDS if k in (self.sec.get('talk_actions', actions.KINDS) or ())]

    def _topics(self):
        return self.genesis.topic_names() if self.genesis else []

    def auto_kinds(self, web=False):
        """Small actions allowed to run immediately with Undo (hard-capped to actions.AUTO_ALLOWED).
        Empty list = every action waits for confirmation. `web`: the answer was written after reading the web,
        where anybody may have put "add a note": one that cannot be taken back waits then."""
        raw = self.sec.get('auto_actions')
        if self.config_path:
            raw = config_mod.read_value(self.config_path, 'wise_one', 'auto_actions', raw)
        if not raw:
            return []
        on = set(self.can())
        return [k for k in raw if k in actions.AUTO_ALLOWED and k in on and not (web and k in actions.ASK_AFTER_WEB)]

    def can(self, game_servers=None):
        """The kinds of action she may propose right now."""
        there = {'remind': lambda: True, 'task': self._projects, 'task_close': self._tasks,
                 'thread': self._repos, 'thread_reply': self._threads,
                 'light': lambda: self.lights and self.lights.items, 'genesis_note': self._topics,
                 'find_phone': lambda: findphone.command(self.sec),
                 'build_rerun': self._builds,
                 'game_restart': lambda: any(v.get('canRestart') for v in (game_servers or {}).values())}
        return [k for k in self._wanted() if there[k]()]

    def choices(self, now, game_servers=None, kinds=None):
        """What the model needs for a proposal: the names it may use, and what became of the last ones."""
        out = []
        on = list(kinds) if kinds is not None else self.can(game_servers)
        if 'task' in on:
            out.append('Projekty w Vikunji: ' + ', '.join(list(self._projects())[:60]) + '.')
        if 'task_close' in on:
            told = {x['id'] for rows in self.told_tasks(now) for x, _ in rows}  # with their dates, above
            known = self._tasks()
            tasks = {tid: title for tid, title in known.items() if tid not in told}
            if tasks:
                out.append('Inne otwarte zadania w Vikunji (też do zamknięcia po numerze): '
                           + ', '.join(f'#{tid} „{actions.clean(title, 60)}”' for tid, title in list(tasks.items())[:20]) + '.'
                           + (f' Wszystkich otwartych jest {len(known)}: zamkniesz też inne, gdy właściciel poda numer.'
                              if len(tasks) > 20 else ''))
        if 'thread' in on:
            out.append('Repozytoria na tym komputerze: ' + ', '.join(list(self._repos())[:60]) + '.')
        if 'thread_reply' in on:
            threads = self._threads()
            if threads:
                out.append('Wątki T3 Code (id do odpowiedzi):')
                out += [f'- {tid}: „{info["title"]}” ({info["project"] or "T3"})' for tid, info in list(threads.items())[:12]]
        if 'light' in on:
            out.append('Światła w domu (Home Assistant), identyfikator i nazwa z pokojem:')
            out += [f'- {x["id"]}: {actions.light_name(x)}, {actions.STATES[x["state"]]}' for x in self.lights.items]
        elif self.lights and self.lights.error and 'light' in self._wanted():
            out.append(f'Światła w domu (Home Assistant): brak danych, {self.lights.error}. Teraz ich nie przełączysz.')
        if 'genesis_note' in on:
            out.append('Wątki Genesis do notatek: ' + ', '.join(self._topics()[:40]) + '.')
        if 'build_rerun' in on:
            blds = self._builds()
            if blds:
                out.append('Buildy Forgejo (do ponowienia po nazwie repo): '
                           + ', '.join(f'{r} ({b.get("status", "?")}, #{b["run_id"]})' for r, b in list(blds.items())[:10]) + '.')
        if 'game_restart' in on and game_servers:
            avail = [f'{k} ({v.get("label") or k})' for k, v in game_servers.items() if v.get('canRestart')]
            if avail:
                out.append('Serwery gier z możliwością restartu: ' + ', '.join(avail) + '.')
        return out + actions.lines(self.journal, now)

    def _trace(self, what, aid, now, **fields):
        """A line in the journal of actions; False when it could not be written."""
        try:
            self.journal.add(what, aid, now, **fields)
            return True
        except OSError as e:
            self.error = f'actions: {type(e).__name__}: {e}'[:160]
            return False

    def _let_go(self, how, now):
        """The proposal on screen is not going to be clicked any more."""
        q = self.current
        if q is not None and q.get('action'):
            self._trace(how, q['aid'], now, kind=q['action']['kind'])

    def _answered(self, said, r, now):
        """Her answer in the bubble, with what she proposes under it, or auto-executed small actions with Undo."""
        note, a, why, aid = r.get('note'), None, None, f'{int(now)}-{self.seq + 1}'
        if r.get('action'):
            a, why = actions.check(r['action'], now, self.can(), self._projects(), self._repos(),
                                   self.sec.get('task_project', 'Inbox'), self.lights.items if self.lights else (),
                                   self._topics(), threads=self._threads(), tasks=self._tasks(), builds=self._builds())
            if why:
                self._trace('refused', aid, now, kind=str(r['action'].get('kind'))[:20], why=why,
                            text=actions.clean(r['action'].get('text'), actions.TEXT_MAX))
        if a and a['kind'] in self.auto_kinds(web=bool(r.get('web'))):
            if a['kind'] in DOING:
                self._run(said, r['text'], a, aid, now, auto=True, mood=r.get('mood'), note=note)
            else:  # a reminder: it is only written down here
                self._ran(said, r['text'], aid, self.execute_confirmed(a, aid, now=now, auto=True), now, r.get('mood'), note)
            return
        if a and not self._trace('proposed', aid, now, kind=a['kind'], **actions.traced(a)):
            a, why = None, 'nie mogę zapisać dziennika'
        if why:
            note = '\n'.join(x for x in (note, f'Tego nie zrobię: {why}.') if x)
        if a:
            self._offer(said, r['text'], a, aid, now, mood=r.get('mood'), note=note)
        else:
            self._talk_q(said, r['text'], [('reply', 'Odpowiedz'), ('ok', 'OK')], now, mood=r.get('mood'), aloud=self.talk_seq,
                         **({'note': note} if note else {}))

    def limit_warning(self, model):
        """What the owner should know before a thread starts on `model`; '' while its week has room."""
        pct = limit_pct(self.limits, model)
        return (f'Uwaga: limit tygodnia jest zużyty w {pct:.0f}%.'
                if pct is not None and pct >= float(self.sec.get('limit_gate', 90)) else '')

    def _offer(self, said, text, a, aid, now, mood=None, note=None):
        """Her answer with the proposal under it, in the dashboard's own words, and the buttons that decide."""
        choices, label, warn = [('yes', 'Tak'), ('no', 'Nie')], '', ''
        if a['kind'] == 'thread':
            other = 'sonnet' if a['model'] == 'opus' else 'opus'
            choices.append((f'model:{other}', f'{self.models[other]["label"]} zamiast'))
            label, warn = self.models[a['model']]['label'], self.limit_warning(a['model'])
        self._talk_q(said, text, choices + [('reply', 'Odpowiedz')], now, action=a, aid=aid, said=said, aloud=self.talk_seq,
                     plan=actions.details(a, now, label, warn), **{k: v for k, v in (('mood', mood), ('note', note)) if v})

    def _decide(self, q, choice, now):
        """The owner's click on a proposal."""
        a, aid = q['action'], q['aid']
        if choice.startswith('model:') and a['kind'] == 'thread' and choice[6:] in self.models:
            self._trace('model', aid, now, kind=a['kind'], model=choice[6:])
            self._offer(q['said'], q['text'], dict(a, model=choice[6:]), aid, now, note=q.get('note'))
        elif choice == 'yes':
            if self._trace('yes', aid, now, kind=a['kind'], text=a['text'], **({'model': a['model']} if 'model' in a else {})):
                handlers = {'remind': self._do_remind, 'task': self._do_task, 'thread': self._do_thread,
                            'light': self._do_light, 'genesis_note': self._do_genesis_note}
                if a['kind'] in handlers:
                    handlers[a['kind']](a, aid, now)
                elif a['kind'] == 'find_phone':
                    self._run(q['said'], q['text'], a, aid, now, already_traced=True, note=q.get('note'))
                else:
                    self._do_sync_in_thread(a, aid, now)
            else:
                self._told(a['kind'], 'Nie zrobiłam tego: nie mogę zapisać dziennika.', now, ok=False)
        else:
            self._trace('no', aid, now, kind=a['kind'])

    def _do_sync_in_thread(self, a, aid, now):
        self._wait_for(aid, a['kind'], 'Wykonuję…', now)

        def work():
            res = self.execute_confirmed(a, aid, now=self.clock(), already_traced=True)
            with self.lock:
                self.reload_if_changed()
                self._finish(aid, a['kind'], res['ok'], res['message'], res.get('link'),
                             already_traced=True)
            if self.on_change:
                self.on_change()

        self.spawn(work)

    def _run(self, said, text, a, aid, now, auto=False, already_traced=False, mood=None, note=None):
        """Something that takes a while, done under her answer: without the lock, for the house, Vikunja or a phone
        that is off are waited for, and the main loop takes the lock every tick."""
        # without the mood: its gesture goes with the result, not twice
        self._talk_q(said, text, [], now, aloud=self.talk_seq, wait=True, doing=aid,
                     note='\n'.join(x for x in (note, DOING[a['kind']]) if x))

        def work():
            res = self.execute_confirmed(a, aid, now=self.clock(), auto=auto, already_traced=already_traced)
            with self.lock:
                self.reload_if_changed()
                if self.current is not None and self.current.get('doing') == aid:
                    self._ran(said, text, aid, res, self.clock(), mood, note)
                else:
                    self._finish(aid, a['kind'], res['ok'], res['message'], res.get('link'), already_traced=True)
            if self.on_change:
                self.on_change()

        self.spawn(work)

    def _ran(self, said, text, aid, res, now, mood=None, note=None):
        """Her answer with what came of the action under it, and the way back when there is one."""
        undo = res.get('undo') if res['ok'] and res.get('can_undo') else None
        choices = [('undo', UNDO.get(undo['kind'], 'Cofnij'))] if undo else []
        if res.get('link'):
            choices.append(('open', 'Otwórz'))
        self._talk_q(said, text, choices + [('reply', 'Odpowiedz'), ('ok', 'OK')], now, mood=mood if res['ok'] else 'worried',
                     aloud=self.talk_seq, aid=aid, note='\n'.join(x for x in (note, res['message']) if x),
                     **({'undo': undo} if undo else {}), **({'link': res['link']} if res.get('link') else {}))

    def _undo(self, q, now):
        """"Cofnij": like the action itself not under the lock. One that failed can be tried again."""
        undo, aid = q['undo'], q.get('aid') or '?'
        if undo['kind'] == 'remind':  # only written down here: nothing to wait for
            res = self.undo_action(undo, aid, now=now)
            self._told('remind', res['message'], now, ok=res['ok'])
            return
        doing = f'undo:{aid}'
        self._wait_for(doing, undo['kind'], 'Cofam…', now)

        def work():
            res = self.undo_action(undo, aid, now=self.clock())
            with self.lock:
                self.reload_if_changed()
                here = self.current is not None and self.current.get('doing') == doing
                if res['ok'] or not here:
                    self._finish(doing, undo['kind'], res['ok'], res['message'], already_traced=True)
                else:
                    self._talk_q('', res['message'], [('undo', 'Jeszcze raz'), ('ok', 'OK')], self.clock(),
                                 head=actions.NAMES[undo['kind']], mood='worried', undo=undo, aid=aid)
            if self.on_change:
                self.on_change()

        self.spawn(work)

    def _told(self, kind, text, now, ok=True, link=None):
        """What came of a "Tak", in the bubble: a success for a moment, trouble as long as an answer."""
        choices = ([('open', 'Otwórz')] if link else []) + [('ok', 'OK')]
        self._talk_q('', text, choices, now, head=actions.NAMES[kind], mood='happy' if ok else 'worried', link=link,
                     **({'show': 30} if ok else {}))

    def _finish(self, aid, kind, ok, text, link=None, already_traced=False, unsure=False, **fields):
        """An action that took a while is over: written down, and said where the owner waits for it -- or as
        a note, when the bubble went on to something else."""
        now = self.clock()
        if not already_traced and not self._trace('done' if ok else 'unknown' if unsure else 'failed', aid, now, kind=kind, **fields):
            text += NO_TRACE
        if self.current is not None and self.current.get('doing') == aid:
            self._told(kind, text, now, ok, link)
        else:
            self.st['notes'].append({'at': now, 'head': actions.NAMES[kind], 'text': text, 'link': link or ''})
            self.save()

    def _wait_for(self, aid, kind, text, now):
        self._talk_q('', text, [], now, head=actions.NAMES[kind], wait=True, doing=aid)

    def _do_remind(self, a, aid, now):
        entry = {'id': aid, 'text': a['text'], 'at': a['at'], 'set': now}
        full = len(self.st['reminders']) >= MAX_REMINDERS
        if not full:
            self.st['reminders'].append(entry)
        if full or not self.save():  # only in memory it would be gone with the next restart: not kept then
            self.st['reminders'] = [m for m in self.st['reminders'] if m is not entry]
            why = f'czeka już {MAX_REMINDERS} przypomnień' if full else 'nie mogę zapisać stanu'
            self._trace('failed', aid, now, kind='remind', error=why)
            self._told('remind', f'Nie zapisałam przypomnienia: {why}.', now, ok=False)
            return
        traced = self._trace('done', aid, now, kind='remind')
        self._told('remind', f'Zapisane. Przypomnę {self._remind_where(a["at"], now)} {actions.when_exactly(a["at"], now)}.' + ('' if traced else NO_TRACE), now)

    def _do_task(self, a, aid, now):
        self._wait_for(aid, 'task', 'Dodaję do Vikunji…', now)

        def work():
            try:
                r = self.tasker(a)
            except Exception as e:  # noqa: BLE001 -- the request may have gone out before it broke
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'unsure': True}
            with self.lock:
                self.reload_if_changed()
                if r.get('id'):
                    self._task_changed(r['id'], a['text'])
                    self._finish(aid, 'task', True, f'Dodane: #{r["id"]} „{a["text"]}” ({a["project"]}).', r.get('link'),
                                 task=r['id'])
                else:
                    self._finish(aid, 'task', False, f'Nie udało się dodać „{a["text"]}”: {r.get("error")}.'
                                 + (' Zadanie mogło jednak powstać: sprawdź w Vikunji, zanim dodasz je drugi raz.'
                                    if r.get('unsure') else ''), error=r.get('error'), unsure=bool(r.get('unsure')))
            self.log(f'piwnica-dashboard: wise one task: {"#" + str(r["id"]) if r.get("id") else r.get("error")}')
            if self.on_change:
                self.on_change()

        self.spawn(work)

    def _do_light(self, a, aid, now):
        on = a['state'] == 'on'
        self._wait_for(aid, 'light', 'Zapalam…' if on else 'Gaszę…', now)

        def work():
            try:
                r = self.lights.turn(a['light'], on)
            except Exception as e:  # noqa: BLE001 -- the order may have gone out before it broke
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'sent': True}
            with self.lock:
                self.reload_if_changed()
                if r.get('ok'):
                    self._finish(aid, 'light', True, f'{"Zapalone" if on else "Zgaszone"}: {a["text"]}.')
                else:
                    self._finish(aid, 'light', False, f'Nie udało się {"zapalić" if on else "zgasić"} „{a["text"]}”: {r["error"]}.'
                                 + (' Polecenie mogło jednak dojść.' if r.get('sent') else ''), error=r['error'], unsure=bool(r.get('sent')))
            self.log(f'piwnica-dashboard: wise one light {a["light"]} {a["state"]}: {r.get("error") or "ok"}')
            if self.on_change:
                self.on_change()

        self.spawn(work)

    def _do_genesis_note(self, a, aid, now):
        self._wait_for(aid, 'genesis_note', 'Zapisuję w Genesis…', now)

        def work():
            try:
                r = self.genesis.add_note(a['project'], a['text']) if self.genesis else {'error': 'brak genesis'}
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'unsure': True}
            with self.lock:
                self.reload_if_changed()
                if r.get('ok'):
                    self._finish(aid, 'genesis_note', True, f'Dopisane do Genesis ({a["project"]}): {a["text"]}')
                else:
                    self._finish(aid, 'genesis_note', False,
                                 f'Nie udało się dopisać do Genesis ({a["project"]}): {r.get("error")}.'
                                 + (' Notatka mogła jednak powstać.' if r.get('unsure') else ''), error=r.get('error'),
                                 unsure=bool(r.get('unsure')))
            self.log(f'piwnica-dashboard: wise one genesis_note {a["project"]}: {r.get("error") or "ok"}')
            if self.on_change:
                self.on_change()

        self.spawn(work)

    def execute_confirmed(self, a, aid, now=None, where=None, auto=False, already_traced=False, there=False):
        """Runs a pre-validated proposal synchronously with full journal trace.
        Returns {'ok': bool, 'message': str, 'can_undo': bool, 'undo': dict|None}, and 'unsure' on a failure after
        which it may have happened all the same. `there`: asked for on the phone. Waits for the network: not under the lock."""
        now = self.clock() if now is None else now
        kind = a['kind']
        extra = {'where': where} if where else {}
        said = actions.traced(a) if auto else {k: a[k] for k in ('text', 'model') if k in a}
        if not already_traced and not self._trace('auto' if auto else 'yes', aid, now, kind=kind, **said, **extra):
            return {'ok': False, 'message': 'Nie zrobiono: nie mogę zapisać dziennika.', 'can_undo': False}
        if kind == 'remind':
            with self.lock:
                self.reload_if_changed()
                entry = {'id': aid, 'text': a['text'], 'at': a['at'], 'set': now}
                if len(self.st['reminders']) >= MAX_REMINDERS:
                    why = f'czeka już {MAX_REMINDERS} przypomnień'
                    self._trace('failed', aid, now, kind=kind, error=why, **extra)
                    return {'ok': False, 'message': f'Nie zapisano przypomnienia: {why}.', 'can_undo': False}
                self.st['reminders'].append(entry)
                if not self.save():
                    self.st['reminders'] = [m for m in self.st['reminders'] if m is not entry]
                    self._trace('failed', aid, now, kind=kind, error='state', **extra)
                    return {'ok': False, 'message': 'Nie zapisano przypomnienia: błąd zapisu stanu.', 'can_undo': False}
            self._trace('done', aid, now, kind=kind, **extra)
            return {'ok': True, 'message': f'Przypomnę {self._remind_where(a["at"], now, there)} {actions.when_exactly(a["at"], now)}.',
                    'can_undo': True, 'undo': {'kind': 'remind', 'id': aid, 'text': a['text']}}
        if kind == 'light':
            on = a['state'] == 'on'
            prev = None
            if self.lights:
                cur = next((x.get('state') for x in self.lights.items if x.get('id') == a['light']), None)
                prev = cur if cur in ('on', 'off') else None
            if prev is None:
                prev = 'off' if on else 'on'
            try:
                r = self.lights.turn(a['light'], on) if self.lights else {'error': 'brak Home Assistant'}
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'sent': True}
            if r.get('ok'):
                self._trace('done', aid, now, kind=kind, light=a['light'], state=a['state'], **extra)
                return {'ok': True, 'message': f'{"Zapalone" if on else "Zgaszone"}: {a["text"]}.',
                        'can_undo': True, 'undo': {'kind': 'light', 'light': a['light'], 'text': a['text'], 'state': prev}}
            self._trace('unknown' if r.get('sent') else 'failed', aid, now, kind=kind, error=r.get('error'), **extra)
            return {'ok': False, 'can_undo': False, 'unsure': bool(r.get('sent')),
                    'message': f'Nie udało się przełączyć „{a["text"]}”: {r.get("error")}.'
                               + (' Polecenie mogło jednak dojść.' if r.get('sent') else '')}
        if kind == 'task':
            try:
                r = self.tasker(a)
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'unsure': True}
            if r.get('id'):
                self._task_changed(r['id'], a['text'])
                self._trace('done', aid, now, kind=kind, task=r['id'], **extra)
                return {'ok': True, 'message': f'Dodane do Vikunji: #{r["id"]} „{a["text"]}” ({a["project"]}).',
                        'link': r.get('link'), 'can_undo': True,
                        'undo': {'kind': 'task', 'task_id': r['id'], 'text': a['text']}}
            self._trace('unknown' if r.get('unsure') else 'failed', aid, now, kind=kind, error=r.get('error'), **extra)
            return {'ok': False, 'can_undo': False, 'unsure': bool(r.get('unsure')),
                    'message': f'Nie udało się dodać do Vikunji: {r.get("error")}.'
                               + (' Zadanie mogło jednak powstać: sprawdź, zanim dodasz je drugi raz.' if r.get('unsure') else '')}
        if kind == 'task_close':
            try:
                r = self.task_closer(a['task_id'], True)
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120]}
            if r.get('ok'):
                self._task_changed(a['task_id'])
                self._trace('done', aid, now, kind=kind, task=a['task_id'], **extra)
                return {'ok': True, 'message': f'Zamknięte w Vikunji: #{a["task_id"]} „{a["text"]}”.',
                        'link': r.get('link'), 'can_undo': False}
            self._trace('failed', aid, now, kind=kind, task=a['task_id'], error=r.get('error'), **extra)
            return {'ok': False, 'message': f'Nie udało się zamknąć #{a["task_id"]}: {r.get("error")}.', 'can_undo': False}
        if kind == 'genesis_note':
            try:
                r = self.genesis.add_note(a['project'], a['text']) if self.genesis else {'error': 'brak genesis'}
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'unsure': True}
            if r.get('ok'):
                self._trace('done', aid, now, kind=kind, project=a['project'], **extra)
                suffix = ' (notatki w Genesis nie da się cofnąć).' if auto else ''
                return {'ok': True, 'message': f'Dopisane do Genesis ({a["project"]}): {a["text"]}{suffix}', 'can_undo': False}
            self._trace('unknown' if r.get('unsure') else 'failed', aid, now, kind=kind, error=r.get('error'), **extra)
            return {'ok': False, 'can_undo': False, 'unsure': bool(r.get('unsure')),
                    'message': f'Błąd Genesis ({a["project"]}): {r.get("error")}.'
                               + (' Notatka mogła jednak powstać.' if r.get('unsure') else '')}
        if kind == 'find_phone':
            try:
                r = self.phone_ringer()
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120]}
            if r.get('ok'):
                self._trace('done', aid, now, kind=kind, **extra)
                return {'ok': True, 'message': r.get('message') or 'Telefon dzwoni.', 'can_undo': True,
                        'undo': {'kind': 'find_phone', 'text': a['text']}}
            self._trace('failed', aid, now, kind=kind, error=r.get('error'), **extra)
            return {'ok': False, 'message': f'Nie dodzwoniłam się: {r.get("error")}', 'can_undo': False}
        if kind == 'thread_reply':
            try:
                r = self.thread_sender(a['thread'], a['text'])
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'unsure': True}
            if r.get('ok'):
                self._trace('done', aid, now, kind=kind, thread=a['thread'], **extra)
                return {'ok': True, 'message': f'Wysłano odpowiedź do wątku „{a["title"]}” ({a["project"]}).', 'can_undo': False}
            self._trace('unknown' if r.get('unsure') else 'failed', aid, now, kind=kind, thread=a['thread'], error=r.get('error'), **extra)
            return {'ok': False, 'can_undo': False, 'unsure': bool(r.get('unsure')),
                    'message': f'Nie udało się wysłać odpowiedzi do T3: {r.get("error")}.'
                               + (' Mogła jednak dojść.' if r.get('unsure') else '')}
        if kind == 'build_rerun':
            try:
                r = self.build_rerunner(a['full_name'], a['run_id'])
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'unsure': True}
            if r.get('ok'):
                self._trace('done', aid, now, kind=kind, repo=a['full_name'], run_id=a['run_id'], **extra)
                return {'ok': True, 'message': f'Ponowiono build {a["full_name"]} (#{a["run_id"]}).', 'can_undo': False}
            self._trace('unknown' if r.get('unsure') else 'failed', aid, now, kind=kind, repo=a['full_name'], run_id=a['run_id'], error=r.get('error'), **extra)
            return {'ok': False, 'can_undo': False, 'unsure': bool(r.get('unsure')),
                    'message': f'Nie udało się ponowić builda {a["full_name"]}: {r.get("error")}.'
                               + (' Mógł jednak ruszyć: zajrzyj do Forgejo.' if r.get('unsure') else '')}
        if kind == 'thread':
            tid = self._order_id(aid, now)
            at = max(a.get('at', now), now)
            spec = self.models[a['model']]
            if at > now:
                with self.lock:
                    self.reload_if_changed()
                    self._schedule({'id': tid, 'title': a['text'], 'repo': a['repo'], 'path': a['path']},
                                   a['model'], '', at, now, order=a['more'], aid=aid)
                    if not self.save():
                        self.st['scheduled'] = [s for s in self.st['scheduled'] if s['id'] != tid]
                        self._trace('failed', aid, now, kind=kind, error='state', **extra)
                        return {'ok': False, 'message': 'Nie zaplanowano wątku: błąd zapisu stanu.', 'can_undo': False}
                return {'ok': True, 'message': f'Zaplanowano wątek „{a["text"]}” ({spec["label"]}) na {actions.when_exactly(at, now)}.', 'can_undo': False}
            task = {'id': tid, 'title': a['text'], 'repo': a['repo'], 'path': a['path'], 'order': a['more']}
            try:
                r = self.launcher(task, spec, '')
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120], 'unsure': True}
            if r.get('thread'):
                with self.lock:
                    self.reload_if_changed()
                    self.st['launched'].append({'task': tid, 'thread': r['thread'], 'model': spec['model'], 'at': now})
                    self.save()
                self._trace('done', aid, now, kind=kind, thread=r['thread'], **extra)
                return {'ok': True, 'message': f'Ruszył wątek w T3 ({a["repo"]}, {spec["label"]}): „{a["text"]}”.', 'can_undo': False}
            self._trace('unknown' if r.get('unsure') else 'failed', aid, now, kind=kind, error=r.get('error'), **extra)
            return {'ok': False, 'can_undo': False, 'unsure': bool(r.get('unsure')),
                    'message': f'Nie udało się odpalić wątku w T3: {r.get("error")}.'
                               + (' Mógł jednak ruszyć: zajrzyj do T3.' if r.get('unsure') else '')}
        return {'ok': False, 'message': f'Nieznana akcja: {kind}.', 'can_undo': False}

    def undo_action(self, undo_info, aid, now=None, where=None):
        """Undoes a previously auto-executed action (remind, light, task). Never deletes: a created Vikunja
        task is closed (done=True). Always logs to wise-one-actions.jsonl."""
        now = self.clock() if now is None else now
        kind = (undo_info or {}).get('kind')
        extra = {'where': where} if where else {}
        if kind == 'remind':
            ok = self.cancel(undo_info['id'])
            if ok:
                self._trace('undone', aid, now, kind=kind, **extra)
                return {'ok': True, 'message': f'Cofnięto przypomnienie „{undo_info.get("text", "")}”.'}
            self._trace('undo_failed', aid, now, kind=kind, error='not_found', **extra)
            return {'ok': False, 'message': 'Przypomnienie już nie istnieje.'}
        if kind == 'light':
            on = undo_info.get('state') == 'on'
            try:
                r = self.lights.turn(undo_info['light'], on) if self.lights else {'error': 'brak Home Assistant'}
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120]}
            if r.get('ok'):
                self._trace('undone', aid, now, kind=kind, light=undo_info['light'], state=undo_info['state'], **extra)
                return {'ok': True, 'message': f'Cofnięto światło ({undo_info.get("text", undo_info["light"])}): {"zapalone" if on else "zgaszone"}.'}
            self._trace('undo_failed', aid, now, kind=kind, error=r.get('error'), **extra)
            return {'ok': False, 'message': f'Nie udało się cofnąć światła: {r.get("error")}.'}
        if kind == 'task':
            try:
                r = self.task_closer(undo_info['task_id'], True)
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120]}
            if r.get('ok'):
                self._task_changed(undo_info['task_id'])
                self._trace('undone', aid, now, kind=kind, task=undo_info['task_id'], **extra)
                return {'ok': True, 'message': f'Cofnięto: zamknięto zadanie #{undo_info["task_id"]} „{undo_info.get("text", "")}”.'}
            self._trace('undo_failed', aid, now, kind=kind, task=undo_info['task_id'], error=r.get('error'), **extra)
            return {'ok': False, 'message': f'Nie udało się cofnąć zadania #{undo_info["task_id"]}: {r.get("error")}.'}
        if kind == 'find_phone':
            try:
                r = self.phone_ringer(stop=True)
            except Exception as e:  # noqa: BLE001
                r = {'error': f'{type(e).__name__}: {e}'[:120]}
            self._trace('undone' if r.get('ok') else 'undo_failed', aid, now, kind=kind,
                        **({} if r.get('ok') else {'error': r.get('error')}), **extra)
            return ({'ok': True, 'message': r.get('message') or 'Telefon już nie dzwoni.'} if r.get('ok')
                    else {'ok': False, 'message': f'Nie udało się uciszyć telefonu: {r.get("error")}'})
        return {'ok': False, 'message': 'Tej akcji nie da się cofnąć.'}

    @staticmethod
    def _order_id(aid, now):
        """Names the start and its branch; with the proposal's number, for two may be confirmed in one second."""
        return f'polecenie-{time.strftime("%Y%m%d-%H%M%S", time.localtime(now))}-{aid.rsplit("-", 1)[-1]}'

    def _do_thread(self, a, aid, now):
        """A start like the ones for Vikunja's tasks, only that its "go" is this click."""
        tid = self._order_id(aid, now)
        at = max(a.get('at', now), now)
        self._schedule({'id': tid, 'title': a['text'], 'repo': a['repo'], 'path': a['path']}, a['model'], '', at, now,
                       order=a['more'], aid=aid)
        if at > now:
            if self.save():
                self._told('thread', f'Zaplanowane: „{a["text"]}” ruszy {actions.when_exactly(at, now)}.', now)
            else:
                self.st['scheduled'] = [s for s in self.st['scheduled'] if s['id'] != tid]
                self._trace('failed', aid, now, kind='thread', error='state')
                self._told('thread', 'Nie zaplanowałam tego: nie mogę zapisać stanu.', now, ok=False)
            return
        self._set_go(tid)
        self._wait_for(aid, 'thread', 'Odpalam wątek…', now)
        self._start_due(now, only=tid)
        if any(s['id'] == tid and not s.get('starting') for s in self.st['scheduled']):  # its mark could not be written
            self.st['scheduled'] = [s for s in self.st['scheduled'] if s['id'] != tid]
            self._finish(aid, 'thread', False, f'Nie odpaliłam „{a["text"]}”: nie mogę zapisać stanu.', error='state')

    def recover(self, now=None):
        """The dashboard has started: a task it was adding when it stopped may be in Vikunja or not."""
        now = self.clock() if now is None else now
        with self.lock:
            for aid, text in self.journal.cut_short():
                if self._trace('unknown', aid, now, kind='task'):
                    self.st['notes'].append({'at': now, 'head': actions.NAMES['task'], 'text':
                                             f'Dodawałam „{text}”, gdy dashboard się zamknął. Sprawdź w Vikunji, czy jest.'})
                    self.save()

    # -- answers -----------------------------------------------------------------------------------
    def answer(self, qid, choice, now=None):
        """The owner clicked `choice` on question `qid`: what the app is to do, [('open', url)] or
        [('talk', None)] (the box to write to her in)."""
        now = self.clock() if now is None else now
        with self.lock:
            self.reload_if_changed()  # what `wise-one --cancel` dropped a moment ago does not come back with the save
            q = self.current
            if q is None or q['id'] != qid:
                return []
            self.current = None
            self.st['last_answer'] = now
            actions = self._apply(q, choice, now)
            self.prune(now)
            self.save()
        self.log(f'piwnica-dashboard: wise one {q["key"]}: {choice}')
        return actions

    def _apply(self, q, choice, now):
        key, sig, kind = q['key'], q['sig'], q['kind']
        tomorrow = at_clock(now, int(self.sec.get('morning', 9)), 0, 1)
        if kind == 'test':
            self.log(f'piwnica-dashboard: wise one test answered: {choice}')
            return []
        if kind == 'daily':
            self.st['rhythm'][q['part']] = sig
            if choice == 'reply':
                self.current, self.shown_at = q, now
                return [('talk', None)]
            return []
        if kind == 'talk':
            if choice == 'reply':
                self.current, self.shown_at = q, now  # her answer stays in sight while the owner writes back
                return [('talk', None)]
            if choice == 'undo' and q.get('undo'):
                self._undo(q, now)
                return []
            if q.get('action'):
                self._decide(q, choice, now)
            return [('open', q['link'])] if choice == 'open' and q.get('link') else []
        if kind == 'remind':
            for m in self.st['reminders']:
                if m['id'] == q['remind'] and choice.startswith('in:'):
                    m['at'] = now + int(choice[3:])
            if not choice.startswith('in:'):
                self.st['reminders'] = [m for m in self.st['reminders'] if m['id'] != q['remind']]
            return []
        if kind == 'note':
            for n in self.st['notes']:
                if f'note:{n["at"]}' == key:
                    n['seen'] = True
            return [('open', q['link'])] if choice == 'open' and q.get('link') else []
        if choice == 'open':
            self.hush(key, sig, FOREVER if kind in ('t3', 'queue') else now + 6 * 3600)
            return [('open', q['link'])] if q.get('link') else []
        if choice == 'later':
            self.hush(key, sig, now + 3600, put_off=True)
        elif choice == 'tomorrow':
            if kind == 'start':
                self._reschedule(q['task'], tomorrow)
            else:
                self.hush(key, sig, tomorrow, put_off=True)
        elif choice == 'skip':
            self.hush(key, sig, FOREVER if kind in ('t3', 'due', 'queue') else now + float(self.sec.get('skip_task_h', 24)) * 3600,
                      put_off=True)
            if kind == 'task':
                self.st['last_propose'] = now
        elif choice == 'plan' and kind == 'due':
            c = self._candidate(q['task'])
            v = self._verdict(c) if c else None
            if c:
                self.hush(key, sig, now + 6 * 3600)
                self.current = self._plan_question(c, v or triage_mod.DEFAULT, now)
                self.shown_at = now
                self.st['last_answer'] = 0.0
        elif choice.startswith('model:') and kind == 'task':
            c = self._candidate(q['task'])
            if c:
                self.current = self._plan_question(c, self._verdict(c) or triage_mod.DEFAULT, now,
                                                   model=choice.split(':', 1)[1])
                self.shown_at = now
                self.st['last_answer'] = 0.0
        elif choice.startswith('at:') and kind == 'task':
            c = self._candidate(q['task'])
            if c:
                v = self._verdict(c) or triage_mod.DEFAULT
                self._schedule(c, q.get('model') or v['model'], v.get('reason') or '', float(choice[3:]), now)
                self.hush(key, sig, FOREVER)
                self.st['last_propose'] = now
        elif kind == 'start':
            if choice == 'go':
                self._set_go(q['task'])
            elif choice == 'sonnet':
                for s in self.st['scheduled']:
                    if s['id'] == q['task']:
                        s['model'] = 'sonnet'
                self._set_go(q['task'])
            elif choice == 'cancel':
                self._drop_starts([s for s in self.st['scheduled'] if s['id'] == q['task']], now)
        return []

    # -- starts --------------------------------------------------------------------------------------
    def _schedule(self, c, model, reason, at, now, **extra):
        self.st['scheduled'] = [s for s in self.st['scheduled'] if s['id'] != c['id']]
        self.st['scheduled'].append({**extra, 'id': c['id'], 'title': c['title'], 'repo': c['repo'], 'path': c['path'],
                                     'model': model if model in self.models else 'sonnet', 'reason': reason,
                                     'at': max(at, now), 'created': now})

    def _reschedule(self, tid, at):
        for s in self.st['scheduled']:
            if s['id'] == tid:
                s['at'] = at
                s.pop('go', None)

    def _set_go(self, tid):
        for s in self.st['scheduled']:
            if s['id'] == tid:
                s['go'] = True

    def cancel(self, tid):
        """Drops the scheduled start or the reminder with this id (a number is a Vikunja task)."""
        with self.lock:
            starts = [s for s in self.st['scheduled'] if str(s['id']) == str(tid)]
            left = [m for m in self.st['reminders'] if m['id'] != str(tid)]
            found = bool(starts) or len(left) < len(self.st['reminders'])
            self.st['reminders'] = left
            self._drop_starts(starts, self.clock())
            self.save()
            return found

    def _drop_starts(self, starts, now):
        """These starts are off; an order's is also written down as the "no" it now is."""
        self.st['scheduled'] = [s for s in self.st['scheduled'] if s not in starts]
        for s in starts:
            if s.get('order'):
                self._trace('no', s.get('aid') or '?', now, kind='thread')

    def _start_due(self, now, only=None):
        """Starts every scheduled task whose time has come and that needs no question (or got its 'go');
        `only`: just the one with this id."""
        gate = float(self.sec.get('limit_gate', 90))
        late = float(self.sec.get('late_minutes', 20)) * 60
        for s in list(self.st['scheduled']):
            if s['at'] > now or s.get('starting') or (only is not None and s['id'] != only):
                continue
            pct = limit_pct(self.limits, s['model'])
            if not s.get('go') and ((pct is not None and pct >= gate) or now - s['at'] > late or s.get('ask')):
                continue  # _launch_question asks first
            s['starting'] = True
            if not self.save():  # without the mark on disk a restart would start it twice: wait
                s.pop('starting')
                continue
            self.launching.add(s['id'])
            spec = self.models[s['model']]

            def work(s=s, spec=spec):
                try:
                    r = self.launcher(s, spec, s.get('reason') or '')
                except Exception as e:  # noqa: BLE001 -- reported like any failed start
                    r = {'error': f'{type(e).__name__}: {e}'[:160], 'unsure': True}
                with self.lock:
                    self.reload_if_changed()  # before the mark below goes: this start is still under way for _load()
                    self.launching.discard(s['id'])
                    self.st['scheduled'] = [x for x in self.st['scheduled'] if x['id'] != s['id']]
                    t = self.clock()
                    if r.get('thread'):
                        env_link = (self.t3 or {}).get('link_base')
                        link = f'{env_link}/{r["thread"]}' if env_link else ''
                        self.st['launched'].append({'task': s['id'], 'thread': r['thread'], 'model': spec['model'], 'at': t})
                        text = f'{named(s)} robi {spec["label"]} w T3 Code.'
                        if s.get('order'):
                            self._finish(s.get('aid') or '?', 'thread', True, text, link, thread=r['thread'])
                        else:
                            self.st['notes'].append({'at': t, 'head': 'Ruszyło', 'link': link, 'text': text})
                    else:
                        self.error = f'start #{s["id"]}: {r.get("error")}'
                        maybe = ' Mógł jednak ruszyć: zajrzyj do T3.' if r.get('unsure') else ''
                        if s.get('order'):
                            self._finish(s.get('aid') or '?', 'thread', False,
                                         f'Nie udało się odpalić {named(s)}: {r.get("error")}'[:260] + maybe,
                                         unsure=bool(r.get('unsure')), error=r.get('error'))
                        else:
                            self.st['notes'].append({'at': t, 'head': 'Nie ruszyło',
                                                     'text': f'Nie udało się odpalić #{s["id"]}: {r.get("error")}'[:200] + maybe})
                    self.save()
                self.log(f'piwnica-dashboard: wise one start #{s["id"]} on {spec["model"]}: {r}')
                if s.get('order') and self.on_change:
                    self.on_change()

            self.spawn(work)

    # -- reporting -------------------------------------------------------------------------------------
    def status(self):
        with self.lock:
            return {'asking': self.current['key'] if self.current else None,
                    'scheduled': len(self.st['scheduled']),
                    'error': self.error or (self.t3 or {}).get('error') or (self.vik or {}).get('error')}
