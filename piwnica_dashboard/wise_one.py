"""Wise One asks: what waits for the owner in T3 Code, which Vikunja due dates are near or past, and which
task to hand to an agent, when and on which model (Sonnet by default, Opus for a hard one).

Pure logic, no GTK: app.py feeds it the collectors' results (collect/t3code.py, collect/vikunja.py, the
Claude limits) and shows the question step() returns in the character's speech bubble (mascot.py);
a click comes back through answer(). One question at a time, with a pause between two of them and
none in the quiet hours. What concerns the project in hand comes first, and a short sentence says
what she noticed (context.py; `context = false` in [wise_one] turns both off).

Asked about a task, the owner picks a time; at that time a T3 Code thread is started for it (`t3 thread
start`, in a new worktree) with the model triage.py chose, unless the week's limit for that model is
nearly used up -- then Wise One asks again. Nothing is written to Vikunja: the thread claims the task.

She also answers: what the owner writes to her (`piwnica-dashboard talk`) comes in through said(), stands
in the bubble while talk.py asks `claude -p` in a thread, and is replaced by her answer. That is the
owner's own doing, so it shows at once: in the quiet hours, during a game, in front of a question.

State (snoozes, answers, triage verdicts, scheduled starts) lives in
$XDG_STATE_HOME/piwnica-dashboard/wise-one.json, so a restart forgets nothing.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time

from . import context
from . import triage as triage_mod

FOREVER = 4102444800  # 2100-01-01: "do not ask about this again" (until its signature changes)
WEEKDAYS = ('pon', 'wt', 'śr', 'czw', 'pt', 'sob', 'nd')
T3_TEXT = {
    'question': ('Decyzja w T3', 'W „{project}” wątek „{title}” czeka na Twoją odpowiedź.'),
    'plan': ('Plan do akceptacji', '„{title}” ({project}) ma gotowy plan. Akceptujesz?'),
    'failed': ('Coś padło', 'Wątek „{title}” ({project}) skończył się błędem.'),
    'finished': ('Wątek skończył', '„{title}” ({project}) skończył pracę. Zerkniesz?'),
}
DEFAULT_MODELS = {
    'sonnet': {'provider': 'claudeAgent', 'model': 'claude-sonnet-5-6', 'effort': 'medium', 'label': 'Sonnet 5.6'},
    'opus': {'provider': 'claudeAgent', 'model': 'claude-opus-5-6', 'effort': 'high', 'label': 'Opus 5.6'},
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


def fmt_when(ts, now):
    """'dziś 21:00', 'jutro 9:00', 'wczoraj 18:00' or 'pon 15.12 18:00' in local time."""
    t, n = time.localtime(ts), time.localtime(now)
    days = (time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1))
            - time.mktime((n.tm_year, n.tm_mon, n.tm_mday, 12, 0, 0, 0, 0, -1))) // 86400
    hm = f'{t.tm_hour}:{t.tm_min:02d}'
    word = {0: 'dziś', 1: 'jutro', -1: 'wczoraj'}.get(int(days))
    return f'{word} {hm}' if word else f'{WEEKDAYS[t.tm_wday]} {t.tm_mday}.{t.tm_mon:02d} {hm}'


def at_clock(now, hh, mm, day_offset=0):
    n = time.localtime(now)
    return time.mktime((n.tm_year, n.tm_mon, n.tm_mday + day_offset, hh, mm, 0, 0, 0, -1))


def slot_time(slot, now):
    """Unix time of a [wise_one] slot: 'teraz' / 'now', 'HH:MM' (today, or tomorrow once past),
    'jutro HH:MM', '+2h' / '+30m'. None for one that cannot be read."""
    s = str(slot).strip().lower()
    if s in ('teraz', 'now'):
        return now
    m = re.fullmatch(r'\+(\d+)\s*([hm])', s)
    if m:
        return now + int(m.group(1)) * (3600 if m.group(2) == 'h' else 60)
    m = re.fullmatch(r'(jutro\s+|tomorrow\s+)?(\d{1,2}):(\d{2})', s)
    if not m:
        return None
    hh, mm = int(m.group(2)), int(m.group(3))
    if hh > 23 or mm > 59:
        return None
    if m.group(1):
        return at_clock(now, hh, mm, 1)
    t = at_clock(now, hh, mm)
    return t if t > now else at_clock(now, hh, mm, 1)


def in_quiet(now, quiet):
    """[from_hour, to_hour] of the night (e.g. [23, 8]); [] or equal hours = never quiet."""
    try:
        a, b = (int(v) for v in quiet)
    except (TypeError, ValueError):
        return False
    h = time.localtime(now).tm_hour
    return (a <= h < b) if a < b else (h >= a or h < b) if a > b else False


def limit_pct(limits, model):
    """Highest weekly use (%) that counts for the model among the Claude limits, None when unknown."""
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


def brief(task, model_label, reason):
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
    return [t3, 'thread', 'start', task['path'], '-', '--title', f'#{task["id"]} {task["title"]}'[:120],
            '--provider', spec['provider'], '--model', spec['model'], '--option', f'effort={spec["effort"]}',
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
    """Starts the T3 Code thread for a task. {'thread': id} or {'error': why}."""
    exe = shutil.which(t3) if not t3.startswith('/') else t3
    if not exe:
        return {'error': 't3 not found'}
    if not task.get('path') or not os.path.isdir(task['path']):
        return {'error': f'no repo at {task.get("path")}'}
    cmd = start_command(exe, task, spec, base_ref(task['path'], run=run))
    try:
        p = run(cmd, input=brief(task, spec.get('label') or spec['model'], reason), capture_output=True, text=True,
                timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return {'error': f'{type(e).__name__}: {e}'[:160]}
    tid = thread_id(p.stdout) if p.returncode == 0 else None
    if not tid:
        return {'error': f't3 exit {p.returncode}: {(p.stderr or p.stdout or "").strip()[-140:]}'}
    return {'thread': tid}


def in_thread(fn):
    threading.Thread(target=fn, daemon=True).start()


class WiseOne:
    """Decides what Wise One asks next and what an answer does."""

    def __init__(self, sec, path=None, clock=time.time, log=print, spawn=in_thread, triager=None, launcher=None,
                 front=context.front_app, talker=None):
        self.sec = sec or {}
        self.path = path or state_path()
        self.clock, self.log, self.spawn = clock, log, spawn
        self.triager = triager or (lambda task: triage_mod.triage(task, claude=self.sec.get('claude', 'claude'),
                                                                  model=self.sec.get('triage_model', 'claude-sonnet-5-6')))
        self.launcher = launcher or (lambda task, spec, reason: launch(task, spec, reason, t3=self.sec.get('t3', 't3')))
        self.talker = talker  # (what the owner said, now) -> {'text', 'mood', 'error'} (talk.Talker.answer); None = off
        self.talking = None  # what the owner said, while the answer is on its way
        self.heard = []  # said meanwhile, oldest first
        self.talk_seq = 0
        self.on_change = None  # called from the answering thread when the bubble has something new
        self.models = {k: dict(DEFAULT_MODELS[k], **(self.sec.get('models') or {}).get(k, {})) for k in DEFAULT_MODELS}
        self.lock = threading.RLock()
        self.t3, self.vik, self.limits, self.game = {}, {}, [], False
        self.front = front if self.sec.get('context', True) else None
        self.current = None  # the question on screen
        self.shown_at = 0.0
        self.triaging = None
        self.error = None
        self.seq = 0
        self.mtime = None
        self.launching = set()  # ids being started right now by this process
        self.st = self._load()

    # -- state ---------------------------------------------------------------------------------
    def _blank(self):
        return {'quiet': {}, 'triage': {}, 'triage_day': ['', 0], 'scheduled': [], 'launched': [], 'notes': [],
                'last_answer': 0.0, 'last_propose': 0.0}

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

    def hush(self, key, sig, until):
        self.st['quiet'][key] = {'sig': sig, 'until': until, 'set': self.clock()}

    def prune(self, now):
        """Old entries out of the state file (answered long ago, launched more than a week ago)."""
        self.st['quiet'] = {k: v for k, v in self.st['quiet'].items()
                            if v.get('until', 0) > now and v.get('set', now) > now - 60 * 86400}
        self.st['launched'] = [x for x in self.st['launched'] if x.get('at', 0) > now - 7 * 86400][-50:]
        self.st['notes'] = self.st['notes'][-10:]

    # -- input -----------------------------------------------------------------------------------
    def feed(self, t3=None, vik=None, limits=None, game=False):
        self.game = game
        if t3 is not None:
            self.t3 = t3
        if vik is not None:
            self.vik = vik
        if limits is not None:
            self.limits = limits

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
            if pct is not None and pct >= gate:
                other = 'sonnet' if s['model'] == 'opus' else None
                choices = [('go', 'Odpal mimo to')] + ([('sonnet', 'Na Sonnecie')] if other else []) + \
                          [('tomorrow', 'Jutro'), ('cancel', 'Anuluj')]
                return self._q(key, s['at'], 'start', 'Limit prawie zużyty',
                               f'Pora na #{s["id"]} „{s["title"]}” ({label}), ale tydzień jest zużyty w {pct:.0f}%.',
                               choices, task=s['id'])
            if s.get('ask'):
                return self._q(key, s['at'], 'start', 'Start przerwany',
                               f'Odpalałam #{s["id"]} „{s["title"]}” ({label}), gdy dashboard się zamknął. '
                               'Sprawdź w T3, czy wątek jest. Odpalić jeszcze raz?',
                               [('go', 'Odpal'), ('cancel', 'Anuluj')], task=s['id'])
            if now - s['at'] > late:
                return self._q(key, s['at'], 'start', 'Spóźniony start',
                               f'Miałam odpalić #{s["id"]} „{s["title"]}” ({label}) {fmt_when(s["at"], now)}. Teraz?',
                               [('go', 'Odpal'), ('tomorrow', 'Jutro'), ('cancel', 'Anuluj')], task=s['id'])
        return None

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

    def _t3_question(self, now):
        kinds = self.sec.get('t3_ask') or list(T3_TEXT)
        order = list(T3_TEXT)
        for it in sorted((self.t3 or {}).get('items') or (),
                         key=lambda it: (order.index(it['kind']), not self._here(it.get('path'), it['project']))):
            key = f't3:{it["id"]}'
            if it['kind'] not in kinds or self.quiet(key, it.get('run'), now):
                continue
            head, text = T3_TEXT[it['kind']]
            return self._q(key, it.get('run'), 't3', head, text.format(title=it['title'], project=it['project'] or 'T3'),
                           [('open', 'Otwórz'), ('later', 'Za godzinę'), ('skip', 'Pomiń')], link=it.get('link'),
                           same=self._here(it.get('path'), it['project']))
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
            choices = [('open', 'Otwórz')] + ([('plan', 'Daj agentowi')] if self._candidate(d['id']) else []) + \
                      [('tomorrow', 'Przypomnij jutro'), ('skip', 'Pomiń')]
            return self._q(key, d['due'], 'due', 'Termin minął' if d['overdue'] else 'Zbliża się termin', text, choices,
                           link=f'{self.sec.get("vikunja_url", "").rstrip("/")}/tasks/{d["id"]}', task=d['id'])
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
                       task=c['id'], model=model, same=self._here(c.get('path')))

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
        if q['kind'] == 'due':
            return any(d['id'] == q.get('task') for d in (self.vik or {}).get('due') or ())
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
        --ask-test`) or a conversation. During a game the others wait, these show anyway."""
        now = self.clock() if now is None else now
        with self.lock:
            q = self.current
            if q is not None and q['kind'] == 'talk':
                if self._talk_stands(q, now):
                    return q
                self.current = None
                return None
            if q is None or q['kind'] != 'test' or now - self.shown_at > float(self.sec.get('ask_timeout_min', 10)) * 60:
                return None
            return q

    def step(self, now=None):
        """The question to show now (the same dict while it stands), or None. Also starts what is due."""
        now = self.clock() if now is None else now
        with self.lock:
            self.reload_if_changed()
            self._start_due(now)
            q = self.current
            if q is not None:
                if q['kind'] == 'talk':
                    if self._talk_stands(q, now):
                        return q
                    self.current = None
                elif not self._still_valid(q, now):
                    self.current = None
                elif now - self.shown_at > float(self.sec.get('ask_timeout_min', 10)) * 60 and q['kind'] != 'note':
                    self.hush(q['key'], q['sig'], now + 3600)  # unanswered: back in an hour, the others get a turn
                    self.current = None
                    self.save()
                else:
                    return q
            if in_quiet(now, self.sec.get('quiet_hours', [23, 8])):
                return None
            if now - self.st['last_answer'] < float(self.sec.get('ask_every', 90)):
                return None
            for make in (self._note_question, self._launch_question, self._t3_question, self._due_question,
                         self._propose_question):
                q = make(now)
                if q is not None:
                    self.current, self.shown_at = self._in_context(q), now
                    return q
            return None

    def test(self, text, now=None):
        """A test question (`wise-one --ask-test`) now, in place of whatever is on screen."""
        now = self.clock() if now is None else now
        with self.lock:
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

    def _talk_q(self, text, body, choices, now, **extra):
        head = text if len(text) <= 160 else text[:159].rstrip() + '…'
        self.current, self.shown_at = self._q('talk', now, 'talk', f'Ty: {head}', body, choices, **extra), now

    def _think(self, text, now):
        """The sentence in the bubble and the answer asked for in a thread (talk.py: one `claude -p` call)."""
        self.talk_seq += 1
        seq = self.talk_seq
        self.talking = text
        self._talk_q(text, '…', [], now, wait=True)

        def work():
            try:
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
                    self._talk_q(text, r['text'], [('reply', 'Odpowiedz'), ('ok', 'OK')], t, mood=r.get('mood'),
                                 **({'note': r['note']} if r.get('note') else {}))
                else:
                    self._talk_q(text, f'Nie mogę teraz odpowiedzieć: {r.get("error") or "brak odpowiedzi"}.',
                                 [('reply', 'Jeszcze raz'), ('ok', 'OK')], t, mood='worried')
            if self.on_change:
                self.on_change()

        self.spawn(work)

    def _talk_stands(self, q, now):
        """Her answer stays for talk_show_min minutes; the sentence she is thinking about, until the answer
        comes (a call that never returns is given up on a minute after its own time limit)."""
        if not q.get('wait'):
            return now - self.shown_at <= float(self.sec.get('talk_show_min', 3)) * 60
        if now - self.shown_at <= float(self.sec.get('talk_timeout', 90)) + 60:
            return True
        self.talk_seq += 1  # its answer, should it still come, is dropped
        self.talking, self.heard = None, []
        return False

    # -- answers -----------------------------------------------------------------------------------
    def answer(self, qid, choice, now=None):
        """The owner clicked `choice` on question `qid`: what the app is to do, [('open', url)] or
        [('talk', None)] (the box to write to her in)."""
        now = self.clock() if now is None else now
        with self.lock:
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
        if kind == 'talk':
            if choice != 'reply':
                return []
            self.current, self.shown_at = q, now  # her answer stays in sight while the owner writes back
            return [('talk', None)]
        if kind == 'note':
            for n in self.st['notes']:
                if f'note:{n["at"]}' == key:
                    n['seen'] = True
            return [('open', q['link'])] if choice == 'open' and q.get('link') else []
        if choice == 'open':
            self.hush(key, sig, FOREVER if kind == 't3' else now + 6 * 3600)
            return [('open', q['link'])] if q.get('link') else []
        if choice == 'later':
            self.hush(key, sig, now + 3600)
        elif choice == 'tomorrow':
            if kind == 'start':
                self._reschedule(q['task'], tomorrow)
            else:
                self.hush(key, sig, tomorrow)
        elif choice == 'skip':
            self.hush(key, sig, FOREVER if kind in ('t3', 'due') else now + float(self.sec.get('skip_task_h', 24)) * 3600)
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
                self.st['scheduled'] = [s for s in self.st['scheduled'] if s['id'] != q['task']]
        return []

    # -- starts --------------------------------------------------------------------------------------
    def _schedule(self, c, model, reason, at, now):
        self.st['scheduled'] = [s for s in self.st['scheduled'] if s['id'] != c['id']]
        self.st['scheduled'].append({'id': c['id'], 'title': c['title'], 'repo': c['repo'], 'path': c['path'],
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
        with self.lock:
            before = len(self.st['scheduled'])
            self.st['scheduled'] = [s for s in self.st['scheduled'] if s['id'] != tid]
            self.save()
            return before != len(self.st['scheduled'])

    def _start_due(self, now):
        """Starts every scheduled task whose time has come and that needs no question (or got its 'go')."""
        gate = float(self.sec.get('limit_gate', 90))
        late = float(self.sec.get('late_minutes', 20)) * 60
        for s in list(self.st['scheduled']):
            if s['at'] > now or s.get('starting'):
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
                    r = {'error': f'{type(e).__name__}: {e}'[:160]}
                with self.lock:
                    self.launching.discard(s['id'])
                    self.st['scheduled'] = [x for x in self.st['scheduled'] if x['id'] != s['id']]
                    t = self.clock()
                    if r.get('thread'):
                        env_link = (self.t3 or {}).get('link_base')
                        link = f'{env_link}/{r["thread"]}' if env_link else ''
                        self.st['launched'].append({'task': s['id'], 'thread': r['thread'], 'model': spec['model'], 'at': t})
                        self.st['notes'].append({'at': t, 'head': 'Ruszyło', 'link': link,
                                                 'text': f'#{s["id"]} „{s["title"]}” robi {spec["label"]} w T3 Code.'})
                    else:
                        self.error = f'start #{s["id"]}: {r.get("error")}'
                        self.st['notes'].append({'at': t, 'head': 'Nie ruszyło',
                                                 'text': f'Nie udało się odpalić #{s["id"]}: {r.get("error")}'[:200]})
                    self.save()
                self.log(f'piwnica-dashboard: wise one start #{s["id"]} on {spec["model"]}: {r}')

            self.spawn(work)

    # -- reporting -------------------------------------------------------------------------------------
    def status(self):
        with self.lock:
            return {'asking': self.current['key'] if self.current else None,
                    'scheduled': len(self.st['scheduled']),
                    'error': self.error or (self.t3 or {}).get('error') or (self.vik or {}).get('error')}
