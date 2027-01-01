"""Vikunja (the owner's single work queue): tasks whose due date is near or past, and tasks an agent
session on this machine may pick up -- for Wise One to ask about. The collectors only read. Two things are
written to Vikunja from here, both for the owner (actions.py): a new task, create_task(), and "done" on one,
close_task(). Nothing here deletes a task or changes what it says (a thread started for one claims it itself,
with a "biorę:" comment).

A task an agent may take names it in its description: "Kto bierze: sesja w repo <repo> (<host>) …".
The repo is looked up under [wise_one] repos_dir (or in the repos map); a task meant for another
host, for the owner, or already taken ("biorę:" without a later "oddaję:") is left out.
"""
import html
import http.client
import os
import re
import socket
import threading
import time
import urllib.parse

from .afterlife import iso
from .poll import Poller, get_json, send_json

TAKER = re.compile(r'Kto bierze\s*:?\s*(.{0,240})', re.S | re.I)
REPO = re.compile(r'sesja\s+w\s+repo\s+([\w.+-]+)(?:\s*\(([^)]*)\))?', re.I)
MAX_BACKOFF = 3600
PROJECTS_EVERY = 3600  # s between two looks at the names of the projects
OPEN_EVERY, OPEN_PAGES = 900, 10  # s between two looks at all open tasks, pages of them at most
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


def project_ids(projects):
    """{name: id} of the projects a task can go to: the first of a name, without the archived ones and
    without Vikunja's own views, which have ids below zero."""
    out = {}
    for p in projects or ():
        name = ' '.join(str(p.get('title') or '').split())
        if name and isinstance(p.get('id'), int) and p['id'] > 0 and not p.get('is_archived'):
            out.setdefault(name, p['id'])
    return out


def create_task(base, tok, project_id, title, text='', send=send_json):
    """One new task: {'id', 'link'}, or {'error'} -- with 'unsure' when the request went out and no answer
    came back: the task may be there. `text` is plain; Vikunja keeps HTML, so it goes escaped."""
    base = (base or '').rstrip('/')
    if not base or not tok:
        return {'error': 'no token' if base else 'no vikunja_url'}
    body = {'title': title, 'description': ''.join(f'<p>{html.escape(row)}</p>' for row in text.splitlines() if row.strip())}
    try:
        t = send(f'{base}/api/v1/projects/{int(project_id)}/tasks', headers={'Authorization': f'Bearer {tok}'},
                 timeout=10, method='PUT', body=body, max_bytes=1 << 20, total=15)
    except (ConnectionRefusedError, socket.gaierror) as e:  # it never got there
        return {'error': f'{type(e).__name__}: {e}'[:120]}
    except (OSError, http.client.HTTPException) as e:
        said_no = str(e).startswith('HTTP 4')  # a refusal; a gateway's 5xx says nothing about the task
        return dict({'error': f'{e if str(e).startswith("HTTP ") else f"{type(e).__name__}: {e}"}'[:120]},
                    **({} if said_no else {'unsure': True}))
    if not isinstance(t, dict) or not isinstance(t.get('id'), int):
        return {'error': 'no task in the answer', 'unsure': True}
    return {'id': t['id'], 'link': f'{base}/tasks/{t["id"]}'}


def close_task(base, tok, task_id, done=True, send=send_json):
    """Marks a Vikunja task done (or reopens it when done=False): {'ok': True, 'id', 'done'} or {'error'}, with
    'unsure' like create_task. Never deletes a task. Vikunja takes what is posted for the whole task and empties
    the fields left out (the description, dates, reminders), so the task is read first and sent back whole."""
    base = (base or '').rstrip('/')
    if not base or not tok:
        return {'error': 'no token' if base else 'no vikunja_url'}
    try:
        tid = int(task_id)
    except (TypeError, ValueError):
        return {'error': 'nieprawidłowy numer zadania'}
    if tid <= 0:
        return {'error': 'nieprawidłowy numer zadania'}
    url, headers = f'{base}/api/v1/tasks/{tid}', {'Authorization': f'Bearer {tok}'}
    try:
        task = send(url, headers=headers, timeout=10, max_bytes=4 << 20, total=15)
    except (OSError, ValueError, http.client.HTTPException) as e:
        return {'error': f'{e if str(e).startswith("HTTP ") else f"{type(e).__name__}: {e}"}'[:120]}
    if not isinstance(task, dict) or task.get('id') != tid:
        return {'error': 'nie mogę odczytać zadania'}
    try:
        send(url, headers=headers, timeout=10, method='POST', body=dict(task, done=bool(done)), max_bytes=4 << 20, total=15)
    except (ConnectionRefusedError, socket.gaierror) as e:
        return {'error': f'{type(e).__name__}: {e}'[:120]}
    except (OSError, http.client.HTTPException) as e:
        msg = str(e)
        if msg.startswith('HTTP 403'):
            return {'error': 'token Vikunji nie ma uprawnień do zamykania zadań'}
        said_no = msg.startswith('HTTP 4')
        return dict({'error': f'{msg if msg.startswith("HTTP ") else f"{type(e).__name__}: {e}"}'[:120]},
                    **({} if said_no else {'unsure': True}))
    return {'ok': True, 'id': tid, 'done': bool(done), 'link': f'{base}/tasks/{tid}'}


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
        self.projects, self.projects_at = {}, None  # {name: id}, for a task the owner asks Wise One to add
        self.open, self.open_at = {}, None  # {id: title}, for a task the owner asks her to close by its number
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
        return {'due': due_items(due, now, self.overdue_max_days), 'candidates': cands,
                'projects': self._projects(tok, now), 'open': self._open(tok, now), 'error': None,
                'at': now, 'open_at': self.open_at}  # when each was read: what was done here since then is newer

    def _open(self, tok, now):
        """Every open task, the last changed first, looked at less often than the rest."""
        if self.open_at is None or now - self.open_at >= OPEN_EVERY:
            found = {}
            try:
                for page in range(1, OPEN_PAGES + 1):
                    rows = self._get('/tasks', tok, filter='done = false', per_page=200, page=page,
                                     sort_by='updated', order_by='desc') or ()
                    new = {t['id']: t.get('title') or '?' for t in rows if t['id'] not in found}
                    found.update(new)
                    if not new:  # the server decides how many a page holds: the end is a page without news
                        break
                self.open, self.open_at = found, now
            except (OSError, ValueError, AttributeError, KeyError, TypeError, http.client.HTTPException):
                pass  # the last ones known; asked again with the next look
        return self.open

    def _projects(self, tok, now):
        """The names once an hour. Without them she cannot add a task; the rest does not wait for them."""
        if self.projects_at is None or now - self.projects_at >= PROJECTS_EVERY:
            try:
                self.projects = project_ids(self._get('/projects', tok, per_page=200))
                self.projects_at = now
            except (OSError, ValueError, AttributeError, http.client.HTTPException):
                pass  # the last ones known; asked again with the next look
        return self.projects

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
