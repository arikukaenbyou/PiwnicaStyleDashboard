"""Vikunja (the owner's single work queue): tasks whose due date is near or past, and tasks an agent
session on this machine may pick up -- for Wise One to ask about. Read-only: nothing is ever written
to Vikunja from here (a thread started for a task claims it itself, with a "biorę:" comment).

A task an agent may take names it in its description: "Kto bierze: sesja w repo <repo> (<host>) …".
The repo is looked up under [wise_one] repos_dir (or in the repos map); a task meant for another
host, for the owner, or already taken ("biorę:" without a later "oddaję:") is left out.
"""
import html
import os
import re
import threading
import time
import urllib.parse

from .afterlife import iso
from .poll import Poller, get_json

TAKER = re.compile(r'Kto bierze\s*:?\s*(.{0,240})', re.S | re.I)
REPO = re.compile(r'sesja\s+w\s+repo\s+([\w.+-]+)(?:\s*\(([^)]*)\))?', re.I)
MAX_BACKOFF = 3600
CLOSED_GAP = 600  # s without a successful look after which what was closed meanwhile is old news


def read_token(path):
    """The API token from token_file (chmod 600), else $VIKUNJA_API_TOKEN; None without one."""
    try:
        with open(os.path.expanduser(path or '')) as f:
            tok = f.read().strip()
        if tok:
            return tok
    except OSError:
        pass
    return (os.environ.get('VIKUNJA_API_TOKEN') or '').strip() or None


def plain(text):
    """Vikunja keeps descriptions as HTML: the text, whitespace squeezed."""
    text = re.sub(r'<br\s*/?>|</p>|</li>', '\n', text or '', flags=re.I)
    text = html.unescape(re.sub(r'<[^>]+>', ' ', text))
    return re.sub(r'[ \t]+', ' ', re.sub(r'\n\s*\n+', '\n', text)).strip()


def repo_index(repos_dir, repos=None, skip=()):
    """{lower-case repo name: path} from the directories in repos_dir plus the explicit repos map, without the
    repos in skip (worked on elsewhere)."""
    out = {}
    base = os.path.expanduser(repos_dir or '')
    if base and os.path.isdir(base):
        for name in os.listdir(base):
            p = os.path.join(base, name)
            if os.path.isdir(os.path.join(p, '.git')) or os.path.isfile(os.path.join(p, '.git')):
                out[name.lower()] = p
    for name, p in (repos or {}).items():
        out[str(name).lower()] = os.path.expanduser(str(p))
    for name in skip or ():
        out.pop(str(name).lower(), None)
    return out


def taker(description, index, host):
    """(repo, path) of the agent session the task is meant for on this host, or None."""
    m = TAKER.search(plain(description))
    if not m:
        return None
    who = m.group(1).strip()
    if re.match(r'właściciel', who, re.I):
        return None  # the owner's own step comes first
    r = REPO.search(who)
    if not r:
        return None
    repo, hosts = r.group(1).rstrip('.,;:'), r.group(2)
    if hosts and host and host.lower() not in hosts.lower():
        return None
    path = index.get(repo.lower())
    return (repo, path) if path else None


def taken(comments):
    """A session took the task ("biorę: …") and has not handed it back ("oddaję: …") since."""
    state = False
    for c in sorted(comments or (), key=lambda c: c.get('created') or ''):
        text = plain(c.get('comment') or '').lower()
        if text.startswith('biorę'):
            state = True
        elif text.startswith('oddaję'):
            state = False
    return state


def due_items(tasks, now, overdue_max_days=30):
    """[{'id', 'title', 'due', 'overdue', 'priority', 'project'}] of the tasks with a due date, soonest first;
    ones overdue for longer than overdue_max_days are old clutter and left out."""
    out = []
    for t in tasks or ():
        due = iso(t.get('due_date') or '')
        if not due or due < 86400 * 365 * 2 or t.get('done'):  # 0001-01-01 = no date
            continue
        if now - due > overdue_max_days * 86400:
            continue
        out.append({'id': t['id'], 'title': t.get('title') or '?', 'due': due, 'overdue': due < now,
                    'priority': t.get('priority') or 0, 'project': t.get('project_id')})
    out.sort(key=lambda d: d['due'])
    return out


class VikunjaCollector:
    """Polls Vikunja every `interval` s in a background thread; sample() never blocks."""

    def __init__(self, base_url, token_file, repos_dir='~/Projects', repos=None, due_days=2, overdue_max_days=30,
                 candidates=5, host=None, interval=300, background=True, fetch=get_json, clock=time.time, skip_repos=()):
        self.base = (base_url or '').rstrip('/')
        self.token_file = token_file
        self.repos_dir, self.repos, self.skip_repos = repos_dir, repos or {}, list(skip_repos or ())
        self.due_days, self.overdue_max_days, self.n_candidates = int(due_days), overdue_max_days, int(candidates)
        self.host = host if host is not None else _hostname()
        self.fetch, self.clock = fetch, clock
        self.interval = interval
        self.poller = Poller(self._fetch, interval, background=background)

    def _get(self, path, tok, **query):
        q = urllib.parse.urlencode(query)
        return self.fetch(f'{self.base}/api/v1{path}' + (f'?{q}' if q else ''),
                          headers={'Authorization': f'Bearer {tok}'}, timeout=10)

    def _fetch(self):
        tok = read_token(self.token_file)
        if not tok:
            return {'due': [], 'candidates': [], 'error': 'no token'}
        now = self.clock()
        # the server caps a page (50 by default): old clutter must not fill it, nor low priorities the other one
        due = self._get('/tasks', tok, filter=f'done = false && due_date > now-{max(1, int(self.overdue_max_days) + 1)}d '
                                              f'&& due_date < now+{max(1, self.due_days)}d',
                        per_page=100, sort_by='due_date', order_by='asc')
        index = repo_index(self.repos_dir, self.repos, self.skip_repos)
        found = []
        for t in self._get('/tasks', tok, filter='done = false', s='Kto bierze', per_page=200,
                           sort_by='priority', order_by='desc') or ():
            who = taker(t.get('description'), index, self.host)
            if who:
                found.append((t, who))
        found.sort(key=lambda tw: (-(tw[0].get('priority') or 0), tw[0].get('created') or ''))
        cands = []
        for t, (repo, path) in found:
            if len(cands) >= self.n_candidates:
                break
            if taken(self._get(f'/tasks/{t["id"]}/comments', tok)):
                continue
            cands.append({'id': t['id'], 'title': t.get('title') or '?', 'repo': repo, 'path': path,
                          'priority': t.get('priority') or 0, 'updated': t.get('updated') or '',
                          'text': plain(t.get('description'))[:2000]})
        return {'due': due_items(due, now, self.overdue_max_days), 'candidates': cands, 'error': None}

    def sample(self):
        p = self.poller.poll()
        # backoff while it fails (Vikunja down, token rotated): 5 min, 10, 20 … up to an hour
        p.interval = min(self.interval * 2 ** min(p.fails, 4), MAX_BACKOFF) if p.fails else self.interval
        if p.value is None:
            return {'due': [], 'candidates': [], 'error': p.error or 'connecting…'}
        return dict(p.value, error=p.value.get('error') or p.error)


class ClosedTasks:
    """Was a task closed since the last look? Any task, by anyone; only its done_at is kept, never
    the title. The first read and the one after a long gap (network down, suspend) only set the mark."""

    def __init__(self, base_url, token_file, interval=60, background=True, fetch=get_json, clock=time.time):
        self.base, self.token_file = (base_url or '').rstrip('/'), token_file
        self.interval, self.fetch, self.clock = interval, fetch, clock
        self.mark, self.ok_at = None, None  # newest done_at seen, time of the last successful read
        self.hit = threading.Event()
        self.poller = Poller(self._fetch, interval, background=background, clock=clock)

    def _fetch(self):
        tok = read_token(self.token_file)
        if not tok:
            raise OSError('no token')
        q = urllib.parse.urlencode({'filter': 'done = true', 'sort_by': 'done_at', 'order_by': 'desc', 'per_page': 1})
        tasks = self.fetch(f'{self.base}/api/v1/tasks?{q}', headers={'Authorization': f'Bearer {tok}'}, timeout=10)
        newest = max((iso(t.get('done_at') or '') or 0 for t in tasks or ()), default=0)
        now = self.clock()
        if self.mark is not None and now - self.ok_at <= max(3 * self.interval, CLOSED_GAP) and newest > self.mark:
            self.hit.set()
        self.mark, self.ok_at = max(newest, self.mark or 0), now

    @property
    def error(self):
        return self.poller.error

    def closed(self):
        """True once for everything closed since the last True; never blocks."""
        p = self.poller.poll()
        p.interval = min(self.interval * 2 ** min(p.fails, 4), MAX_BACKOFF) if p.fails else self.interval
        if not self.hit.is_set():
            return False
        self.hit.clear()
        return True


def _hostname():
    try:
        with open('/etc/hostname', encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return os.uname().nodename
