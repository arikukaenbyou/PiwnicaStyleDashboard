"""[wise_one] link_url: the character's memory is shared with a server, so what she is told on the desktop
and what she is told elsewhere (the owner's Discord) is one memory. The contract is docs/CONTRACT.md,
"pamięć Wise One":

    GET  <link_url>/api/luneta/wise-one/memory    {persona, lessons[], summaries[], recent[]}
    POST <link_url>/api/luneta/wise-one/memory    {turns: [{at, you, she}], notes: [{at, text}]}

Pure logic, no GTK. The owner's own device token opens it (the server refuses every other account), and
only over https or to this machine: these are private conversations. Nothing here raises into an answer:
while the server is away she has what she keeps on this machine and the last memory the server gave, which
is kept in a private file ($XDG_STATE_HOME/piwnica-dashboard/wise-one-link.json, 0600).

What was said before the link was turned on stays on this machine; what she was told to remember for good
(talk.Memory.notes) is sent whole, since it is one list and not a history.
"""
import hashlib
import json
import os
import re
import threading
import time
import urllib.parse

from . import talk
from .collect.afterlife import iso, read_token
from .collect.poll import send_json

ROUTE = '/api/luneta/wise-one/memory'
FRESH = 30  # seconds a memory just pulled is used as it is: two sentences in a row cost one request
RETRY = 300  # no request for this long after one that failed
RETRY_REFUSED = 3600  # ... after the server said no to the request itself (HTTP 4xx): asking again changes nothing
BATCH = 20  # exchanges in one POST
LESSONS, LESSON_MAX = 30, 300
SUMMARIES, SUMMARY_MAX = 3, 1200
RECENT, YOU_MAX, SHE_MAX = 10, 500, 800
OWN = 'desktop'  # recent[].source of what this machine sent itself: it is in the journal here already
WHERE = {'discord': 'na Discordzie'}  # recent[].source -> how the message names the place
ELSEWHERE = 'poza pulpitem'
TOKEN_FILE = '~/.config/piwnica-dashboard/luneta.token'


def link_path(env=os.environ):
    return os.path.join(talk._state(env), 'wise-one-link.json')


def usable(url):
    """A token and private conversations travel here: https, or plain http to this machine only."""
    try:
        u = urllib.parse.urlsplit(str(url or ''))
        host = u.hostname
    except ValueError:
        return False
    return bool(host) and (u.scheme == 'https' or (u.scheme == 'http' and host in ('localhost', '127.0.0.1', '::1')))


def stamp(at):
    """ISO 8601 (UTC, milliseconds) of epoch seconds, the way the server writes its own times."""
    secs, ms = divmod(round(float(at) * 1000), 1000)
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(secs)) + f'.{ms:03d}Z'


def _when(value):
    """Epoch seconds of a time the server gave (ISO 8601, or seconds already), else None."""
    if isinstance(value, bool):
        return None
    return float(value) if isinstance(value, (int, float)) else iso(value)


def _text(item, limit):
    """One line of at most `limit` characters out of a text or of an object with 'text'; '' for anything else."""
    if isinstance(item, dict):
        item = item.get('text')
    return talk._s(item, limit) if isinstance(item, str) and item.strip() else ''


def view(doc):
    """The server's answer as the talker uses it: {'persona', 'lessons': [text], 'summaries': [{'at', 'text'}],
    'recent': [{'at', 'you', 'she', 'where'}]}, the newest last and every text cut to size. A field that is
    missing or has another shape is left out, and so is what this machine sent itself (source "desktop")."""
    doc = doc if isinstance(doc, dict) else {}

    def rows(key):
        return doc[key] if isinstance(doc.get(key), list) else []

    persona = doc.get('persona')
    summaries = [{'at': _when(s.get('at')) if isinstance(s, dict) else None, 'text': _text(s, SUMMARY_MAX)}
                 for s in rows('summaries')]
    recent = []
    for e in rows('recent'):
        if not isinstance(e, dict) or e.get('source') == OWN:
            continue
        you, she, source = _text(e.get('you'), YOU_MAX), _text(e.get('she'), SHE_MAX), e.get('source')
        if you and she:
            recent.append({'at': _when(e.get('at')), 'you': you, 'she': she,
                           'where': WHERE.get(source, ELSEWHERE) if isinstance(source, str) else ELSEWHERE})
    return {'persona': persona.strip()[:talk.PERSONA_MAX] if isinstance(persona, str) else '',
            'lessons': [t for t in (_text(x, LESSON_MAX) for x in rows('lessons')) if t][-LESSONS:],
            'summaries': [s for s in summaries if s['text']][-SUMMARIES:],
            'recent': recent[-RECENT:]}


def body(turns, notes):
    """The POST document for these journal entries (talk.Memory.all) and remembered things (.notes)."""
    return {'turns': [{'at': stamp(e.get('at') or 0), 'you': e['you'], 'she': e['she']} for e in turns],
            'notes': [{'at': stamp(n.get('at') or 0), 'text': n['text']} for n in notes]}


def from_config(sec, log=print, env=os.environ, **kw):
    """The link [wise_one] link_url asks for. None without an address (her memory stays on this machine)
    and for an address that is not https."""
    sec = sec or {}
    url = str(sec.get('link_url') or '').strip()
    if not url:
        return None
    if not usable(url):
        log('piwnica-dashboard: wise one memory link off: link_url has to be https (plain http only to this machine)')
        return None
    return MemoryLink(url, sec.get('link_token_file') or TOKEN_FILE, path=link_path(env), log=log,
                      timeout=sec.get('link_timeout', 4), **kw)


class MemoryLink:
    """One server her memory is shared with. pull() before an answer, push() after it; both give up
    quietly and say why once (the log, `piwnica-dashboard talk --memory`)."""

    def __init__(self, url, token_file=TOKEN_FILE, path=None, fetch=None, clock=time.time, log=print, timeout=4):
        self.url = url.rstrip('/') + ROUTE
        self.token_file, self.token = token_file, None
        self.path = path or link_path()
        self.fetch, self.clock, self.log, self.timeout = fetch or send_json, clock, log, float(timeout)
        self.lock = threading.Lock()
        self.retry_at = 0.0  # no request before this time
        self.error = None  # the last trouble, None once a request went through
        self.off = None  # why nothing is asked any more in this run: the server refuses this token
        self.st = self._read()  # {'doc': view(), 'pulled_at', 'sent_until', 'notes_sent'}

    def begin(self, memory):
        """With her journal at hand, before the first answer. Linked for the first time: what the journal
        holds by now was said before the link and stays on this machine."""
        with self.lock:
            if not isinstance(self.st.get('sent_until'), (int, float)):
                self.st['sent_until'] = max([e['at'] for e in memory.all() if isinstance(e.get('at'), (int, float))] or [0])
                self._save()

    def _read(self):
        try:
            with open(self.path, encoding='utf-8') as f:
                st = json.load(f)
        except (OSError, ValueError):
            return {}
        return st if isinstance(st, dict) else {}

    def _save(self):
        try:
            talk._write(self.path, json.dumps(self.st, ensure_ascii=False))
        except OSError as e:
            self._say(f'cannot write {self.path}: {e}')

    def _say(self, msg):
        """Into the log, once for the same trouble in a row."""
        if msg != self.error:
            self.log(f'piwnica-dashboard: wise one memory link: {msg}')
        self.error = msg

    def _auth(self):
        if self.token is None:
            self.token = read_token(self.token_file)  # made later: picked up without a restart
        if self.token is None:
            self._say(f'no device token in {self.token_file}')
            return None
        return {'Authorization': f'Bearer {self.token}'}

    def _failed(self, e, now):
        msg = str(e) if str(e).startswith('HTTP ') else f'{type(e).__name__}: {e}'
        m = re.match(r'HTTP (\d{3})', msg)
        status = int(m.group(1)) if m else 0
        if status in (401, 403):
            self.off = True  # not this token's memory: asking again only knocks on a closed door
        refused = 400 <= status < 500 and status not in (408, 429)
        self.retry_at = now + (RETRY_REFUSED if refused else RETRY)
        self._say(msg[:120] + (', off until the dashboard restarts' if self.off else ''))

    def _may(self, now):
        return not self.off and now >= self.retry_at

    def pull(self, now=None, fresh=FRESH):
        """Her memory on the server as view() gives it: asked for when the one at hand is older than `fresh`
        seconds, otherwise (and while the server is away) the last one known. None before the first ever."""
        now = self.clock() if now is None else now
        with self.lock:
            last = self.st['doc'] if isinstance(self.st.get('doc'), dict) else None
            pulled = self.st.get('pulled_at')
            if not self._may(now) or (isinstance(pulled, (int, float)) and 0 <= now - pulled < fresh):
                return last
            auth = self._auth()
        if auth is None:
            return last
        try:
            doc = view(self.fetch(self.url, auth, timeout=self.timeout))
        except Exception as e:  # noqa: BLE001 -- an answer neither waits for this server nor fails with it
            with self.lock:
                self._failed(e, now)
            return last
        with self.lock:
            self.st.update(doc=doc, pulled_at=now)
            self.error = None
            self._save()
        return doc

    def push(self, memory, now=None):
        """Sends what the server does not have yet: the exchanges after the last one sent, BATCH at a time,
        and the remembered things when they changed. The number of exchanges sent."""
        now = self.clock() if now is None else now
        self.begin(memory)
        sent = 0
        for _ in range(5):  # at most 100 exchanges a call, the rest goes with the next answer
            with self.lock:
                if not self._may(now):
                    return sent
                on_disk = self._read().get('sent_until')  # `talk --here` in another process may have sent some
                until = max(self.st['sent_until'], on_disk if isinstance(on_disk, (int, float)) else 0)
                turns = [e for e in memory.all() if isinstance(e.get('at'), (int, float)) and e['at'] > until][:BATCH]
                notes = memory.notes()
                key = hashlib.sha256(json.dumps(notes, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                had = self.st.get('notes_sent')
                if not turns and (key == had or (had is None and not notes)):  # nothing new; never an empty POST
                    return sent
                auth = self._auth()
            if auth is None:
                return sent
            try:
                self.fetch(self.url, auth, timeout=self.timeout, method='POST', body=body(turns, notes))
            except Exception as e:  # noqa: BLE001 -- the journal keeps them: they go with a later answer
                with self.lock:
                    self._failed(e, now)
                return sent
            with self.lock:
                self.st.update(sent_until=max([until] + [e['at'] for e in turns]), notes_sent=key)
                self.error = None
                self._save()
            sent += len(turns)
            if len(turns) < BATCH:
                break
        return sent

    def status(self):
        """For `piwnica-dashboard talk --memory`: what the link has and what troubles it."""
        with self.lock:
            doc = self.st['doc'] if isinstance(self.st.get('doc'), dict) else {}
            return {'url': self.url, 'token': (self.token or read_token(self.token_file)) is not None,
                    'pulled_at': self.st.get('pulled_at'), 'sent_until': self.st.get('sent_until'),
                    'persona': len(doc.get('persona') or ''), 'lessons': len(doc.get('lessons') or ()),
                    'summaries': len(doc.get('summaries') or ()), 'recent': len(doc.get('recent') or ()),
                    'error': self.error}
