"""Genesis coordination CLI (`~/.local/bin/genesis`): active/idle sessions across hosts and live project topics.

Pure logic, no GTK. Read-only snapshot (`genesis status` + `genesis topic list`, cached 60 s) gives Wise One
a shared map of every project across machines, independent of which LLM answers. `topic_show()` fetches the
last notes of a specific topic mentioned in the owner's sentence; `add_note()` writes a note the owner asked
for (actions.py: at once, or after a click when [wise_one] auto_actions does not name it).
"""
import re
import subprocess
import threading
import time

from ..triage import program
from .afterlife import iso

CACHE_TTL = 60  # s between read-only refreshes of status + topic list
STALE = 600  # s after which an old snapshot is not good enough to answer from while a new one is fetched
FAIL_TTL = 120  # s cooldown after an error (e.g. offline server)
SHOW_TTL = 60
SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,60}$')
TOPIC_LINE_RE = re.compile(r'^([a-z0-9][a-z0-9-]{0,60})\s+\((\d+)\)\s+(\S+)\s+(.*)$')
NOTE_RE = re.compile(r'^(\d{4}-\d\d-\d\dT[\d:.]+Z)\s*(.*)$')
NOTE_MAX = 400


def valid_topic(name):
    """Cleaned topic slug matching Genesis naming, or ''."""
    s = str(name or '').strip().lower()
    return s if SLUG_RE.fullmatch(s) else ''


def parse_status(stdout):
    """Active/idle sessions from `genesis status` as concise single lines."""
    out = []
    for raw in (stdout or '').splitlines():
        line = ' '.join(raw.split())
        if not line or line.startswith('Sesje (') or line.startswith('genesis-gate:'):
            continue
        out.append(line[:180])
    return out[:12]


def parse_topics(stdout):
    """[{'topic', 'count', 'at', 'summary'}] from `genesis topic list`, newest first."""
    out = []
    for raw in (stdout or '').splitlines():
        m = TOPIC_LINE_RE.match(raw.strip())
        if not m:
            continue
        out.append({'topic': m.group(1), 'count': int(m.group(2)), 'at': m.group(3), 'summary': m.group(4).strip()[:200]})
    return out


def local(stamp):
    """'02.01 00:03', the local time of an ISO stamp of the server; '' for anything else."""
    at = iso(stamp)
    return time.strftime('%d.%m %H:%M', time.localtime(at)) if at else ''


def parse_show(stdout, limit=4):
    """The last `limit` notes of `genesis topic show <topic>`, one line each. A note starts with its time; the
    lines after it, to the next time, belong to it."""
    notes = []
    for raw in (stdout or '').splitlines():
        line = ' '.join(raw.split())
        if not line or line.startswith('genesis-gate:'):
            continue
        m = NOTE_RE.match(line)
        if m or not notes:
            notes.append(f'{local(m.group(1))} {m.group(2)}' if m else line)
        else:
            notes[-1] += ' ' + line
    return [n[:260] for n in notes[-limit:]]


class Genesis:
    """Cached read-only view + confirmed note writer for the local `genesis` CLI."""

    def __init__(self, exe='genesis', run=subprocess.run, clock=time.time, timeout=5):
        self.exe, self.run, self.clock, self.timeout = exe, run, clock, timeout
        self.lock = threading.Lock()
        self.at = 0.0
        self.retry_at = 0.0
        self.cached = {'sessions': [], 'topics': [], 'error': None}
        self.shows = {}  # topic -> (at, [lines])
        self._refreshing = False

    def _bin(self):
        return program(self.exe)

    def _exec(self, args, timeout=None):
        exe = self._bin()
        if not exe:
            return None, 'brak polecenia genesis'
        try:
            p = self.run([exe, *args], capture_output=True, text=True, timeout=timeout or self.timeout)
        except (OSError, subprocess.SubprocessError) as e:
            return None, f'{type(e).__name__}: {e}'[:120]
        if p.returncode != 0:
            err = (p.stderr or p.stdout or f'exit {p.returncode}').strip().splitlines()[-1]
            return None, err[:120]
        return p.stdout, None

    def _refresh(self):
        now = self.clock()
        st_out, st_err = self._exec(['status'])
        tp_out, tp_err = self._exec(['topic', 'list'])
        if st_err and tp_err:
            with self.lock:
                res = dict(self.cached, error=st_err)
                self.cached, self.retry_at = res, now + FAIL_TTL
                return dict(res)
        with self.lock:
            res = {
                'sessions': parse_status(st_out) if not st_err else self.cached['sessions'],
                'topics': parse_topics(tp_out) if not tp_err else self.cached['topics'],
                'error': None,
                # each with its own age: one of the two commands may fail for hours
                'sessions_at': now if not st_err else self.cached.get('sessions_at'),
                'topics_at': now if not tp_err else self.cached.get('topics_at'),
            }
            self.cached, self.at, self.retry_at = res, now, 0.0
            return dict(res)

    def snapshot(self, background=False):
        """{'sessions': [...], 'topics': [...], 'error': str|None}; cached for CACHE_TTL s.
        When `background=True` and a snapshot of the last STALE s exists, returns it at once and refreshes on a
        daemon thread."""
        now = self.clock()
        start_bg = False
        with self.lock:
            if self.at and now - self.at < CACHE_TTL:
                return dict(self.cached)
            if self.retry_at and now < self.retry_at:
                return dict(self.cached)
            if background and self.at and now - self.at < STALE:
                if not self._refreshing:
                    self._refreshing = True
                    start_bg = True
                warm = dict(self.cached)
            else:
                warm = None
        if warm is not None:
            if start_bg and self._bin():
                def _bg():
                    try:
                        self._refresh()
                    finally:
                        with self.lock:
                            self._refreshing = False
                threading.Thread(target=_bg, name='wise-one-genesis', daemon=True).start()
            elif start_bg:
                with self.lock:
                    self._refreshing = False
            return warm
        if not self._bin():
            return {'sessions': [], 'topics': [], 'error': None}  # not installed on this machine
        return self._refresh()

    def topic_names(self):
        return [t['topic'] for t in self.snapshot(background=True)['topics']]

    def show(self, topic):
        """Last few notes of `topic`, cached SHOW_TTL s."""
        slug = valid_topic(topic)
        if not slug:
            return []
        now = self.clock()
        with self.lock:
            hit = self.shows.get(slug)
            if hit and now - hit[0] < SHOW_TTL:
                return list(hit[1])
        out, err = self._exec(['topic', 'show', slug])
        if err:
            return []
        rows = parse_show(out)
        with self.lock:
            self.shows[slug] = (now, rows)
        return list(rows)

    def add_note(self, topic, text):
        """Confirmed write: `genesis topic note <topic> <text>`. {'ok': True} or {'error': why}."""
        slug = valid_topic(topic)
        if not slug:
            return {'error': 'nieprawidłowa nazwa wątku Genesis'}
        body = ' '.join(str(text or '').split())[:NOTE_MAX]
        if not body:
            return {'error': 'pusta notatka'}
        _, err = self._exec(['topic', 'note', slug, body], timeout=10)
        if err:  # out of time: the note may be there all the same
            return dict({'error': err}, **({'unsure': True} if err.startswith('TimeoutExpired') else {}))
        with self.lock:
            self.at = 0.0  # refreshed next time: the new note is there at once
            self.shows.pop(slug, None)
        return {'ok': True, 'topic': slug}


def mentioned_topics(said, topics):
    """Up to 2 known topic slugs referenced in `said` (by exact slug or space-separated words)."""
    low = ' '.join(str(said or '').lower().split())
    if not low:
        return []
    found = []
    for t in topics:
        slug = t['topic']
        spaced = slug.replace('-', ' ')
        if len(slug) >= 4 and (slug in low or spaced in low):
            found.append(slug)
            if len(found) >= 2:
                break
    return found


def facts(gen, said='', background=True):
    """Short Polish lines for talk.py from Genesis status + topic list (+ details for mentioned topics)."""
    if gen is None:
        return []
    snap = gen.snapshot(background=background)
    out = []

    def old(key):
        """What is too old to pass for now says since when it is known."""
        at = snap.get(key)
        return (time.strftime(', STARE DANE: stan z %d.%m %H:%M, nowszych nie ma', time.localtime(at))
                if at and gen.clock() - at >= STALE else '')
    if snap.get('error') and not snap['sessions'] and not snap['topics']:
        return [f'Genesis (koordynacja projektów): brak danych ({snap["error"]}).']
    if snap['sessions']:
        out.append('Genesis — aktywne i bezczynne sesje agentów (wszystkie komputery' + old('sessions_at') + '):')
        out += [f'- {s}' for s in snap['sessions'][:10]]
    if snap['topics']:
        out.append('Genesis — ostatni stan wątków projektowych' + (f' ({late[2:]})' if (late := old('topics_at')) else '') + ':')
        out += [f'- {t["topic"]}' + (f' ({local(t["at"])})' if local(t["at"]) else '') + f': {t["summary"]}'
                for t in snap['topics'][:12]]
        for slug in mentioned_topics(said, snap['topics']):
            rows = gen.show(slug)
            if rows:
                out.append(f'Genesis — ostatnie wpisy w wątku „{slug}”:')
                out += [f'- {r}' for r in rows]
    return out
