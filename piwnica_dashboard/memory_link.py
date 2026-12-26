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

The dashboard and `piwnica-dashboard talk --here` are two processes with one journal and one state file:
the file is what holds (each change is merged into it under a lock), and one sending runs at a time. A
process keeps for itself only what the file does not say: a field it could not write down, until another
process writes that field, and the whole state when the file is lost.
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
RETRY_REFUSED = 3600  # ... after the server said no to the request itself (HTTP 3xx, 4xx): asking again changes nothing
BATCH = 20  # exchanges in one POST
MAX_ANSWER = 1 << 20  # bytes of an answer that are read: what she takes from it is a few dozen kB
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
    """Epoch seconds of a time the server gave (ISO 8601, or seconds already), else None: also for one
    this machine could not show (the year 30000, a NaN)."""
    if isinstance(value, str):
        try:
            value = iso(value)
        except (OverflowError, ValueError):
            return None
    return talk._at(value)


def _text(item, limit):
    """One line of at most `limit` characters out of a text or of an object with 'text'; '' for anything else."""
    if isinstance(item, dict):
        item = item.get('text')
    return talk._s(item, limit) if isinstance(item, str) and item.strip() else ''


def view(doc):
    """The server's answer as the talker uses it: {'persona', 'lessons': [text], 'summaries': [{'at', 'text'}],
    'recent': [{'at', 'you', 'she', 'source', 'where'}]}, the newest last and every text cut to size. A field
    that is missing or has another shape is left out, and so is what this machine sent itself (source
    "desktop"). A view put through here again comes out the same: that is how the kept copy is read back."""
    doc = doc if isinstance(doc, dict) else {}

    def rows(key):
        return doc[key] if isinstance(doc.get(key), list) else []

    persona = doc.get('persona')
    summaries = [{'at': _when(s.get('at')) if isinstance(s, dict) else None, 'text': _text(s, SUMMARY_MAX)}
                 for s in rows('summaries')]
    recent = []
    for e in rows('recent'):
        if not isinstance(e, dict):
            continue
        you, she = _text(e.get('you'), YOU_MAX), _text(e.get('she'), SHE_MAX)
        source = talk._s(e['source'], 40) if isinstance(e.get('source'), str) else None
        if you and she and source != OWN:
            recent.append({'at': _when(e.get('at')), 'you': you, 'she': she, 'source': source,
                           'where': WHERE.get(source, ELSEWHERE)})
    return {'persona': persona.strip()[:talk.PERSONA_MAX] if isinstance(persona, str) else '',
            'lessons': [t for t in (_text(x, LESSON_MAX) for x in rows('lessons')) if t][-LESSONS:],
            'summaries': [s for s in summaries if s['text']][-SUMMARIES:],
            'recent': recent[-RECENT:]}


def body(turns, notes):
    """The POST document for these journal entries (talk.Memory.all) and remembered things (.notes)."""
    return {'turns': [{'at': stamp(e.get('at') or 0), 'you': e['you'], 'she': e['she']} for e in turns],
            'notes': [{'at': stamp(n.get('at') or 0), 'text': n['text']} for n in notes]}


def mark(e):
    """What tells one exchange of the journal from every other: the last one sent is found again by it,
    whatever the clock did meanwhile."""
    return hashlib.sha256(json.dumps([e.get('at'), e['you'], e['she']], ensure_ascii=False).encode()).hexdigest()[:24]


def pending(past, st):
    """The exchanges of the journal `past` the server does not have yet: those after the last one sent
    (st['sent_mark']), and when that one is not in the journal any more, those later than it
    (st['sent_until']). One without a time (a line broken by hand) is never sent."""
    sent, until = st.get('sent_mark'), st.get('sent_until') or 0
    if isinstance(sent, str):
        for i in range(len(past) - 1, -1, -1):
            if mark(past[i]) == sent:
                return [e for e in past[i + 1:] if e.get('at') is not None]
    return [e for e in past if e.get('at') is not None and e['at'] > until]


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
        self.lock = threading.Lock()  # the fields below
        self.pushing = threading.Lock()  # one push() at a time: a second one waits and sends what is left
        self.retry_at = 0.0  # no request before this time
        self.error = None  # the last trouble, None once a request went through
        self.off = None  # why nothing is asked any more in this run: the server refuses this token
        # fields the file could not take (a full disk), each with what the file had for it then: they go
        # with the next write, unless another process has written that field since
        self.unsaved = {}
        self.st = self._load()  # {'doc': view(), 'pulled_at', 'sent_until', 'sent_mark', 'notes_sent'}

    def begin(self, memory):
        """With her journal at hand, before the first answer. Linked for the first time: what the journal
        holds by now was said before the link and stays on this machine."""
        with self.lock:
            if 'sent_until' in self._look():
                return
            past = memory.all()
            self._keep(unless='sent_until', sent_until=max([e['at'] for e in past if e.get('at') is not None] or [0]),
                       **({'sent_mark': mark(past[-1])} if past else {}))

    def _load(self):
        """The state in the file, only what has the right shape: a file somebody broke costs her the memory
        the server gave last, never an answer."""
        try:
            with open(self.path, encoding='utf-8') as f:
                st = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(st, dict):
            return {}
        out = {'doc': view(st['doc'])} if isinstance(st.get('doc'), dict) else {}
        out.update({k: talk._at(st.get(k)) for k in ('pulled_at', 'sent_until') if talk._at(st.get(k)) is not None})
        out.update({k: st[k] for k in ('sent_mark', 'notes_sent') if isinstance(st.get(k), str)})
        return out

    def _merged(self, disk):
        """The state with `disk` being what the file holds now. A field of the file wins (another process
        may have moved it on), except over what this process could not write down while the file still
        has for it what it had then. What the file does not have (it was removed, or somebody broke it)
        is what this process knew: the next write puts it back."""
        self.unsaved = {k: (v, then) for k, (v, then) in self.unsaved.items() if disk.get(k) == then}
        return {**self.st, **disk, **{k: v for k, (v, _then) in self.unsaved.items()}}

    def _look(self):
        """The state as it stands now: _merged() of the file."""
        self.st = self._merged(self._load())
        return self.st

    def _keep(self, unless=None, **changes):
        """These fields into the file, the others left as another process wrote them; none of them when the
        state has the field `unless` by now (another process was first). False when it could not be
        written: the fields are kept for the next write then."""
        try:
            with talk._held(self.path):
                st = self._merged(self._load())
                if unless is None or unless not in st:
                    st.update(changes)
                talk._write(self.path, json.dumps(st, ensure_ascii=False))
                self.st, self.unsaved = st, {}
            return True
        except OSError as e:
            disk = self._load()  # replaced in one step by whoever writes it: read whole also without the lock
            st = self._merged(disk)
            if unless is None or unless not in st:
                self.unsaved.update({k: (v, disk.get(k)) for k, v in changes.items()})
                st.update(changes)
            self.st = st
            self._say(f'cannot write {self.path}: {e}')
            return False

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

    def _send(self, auth, method='GET', body=None):
        """One request. An answer that is too long or comes too slowly is an error like any other."""
        return self.fetch(self.url, auth, timeout=self.timeout, method=method, body=body, max_bytes=MAX_ANSWER,
                          total=2 * self.timeout)

    def _failed(self, e, now):
        msg = str(e) if str(e).startswith('HTTP ') else f'{type(e).__name__}: {e}'
        if self.token:  # a server may repeat what it was sent: the token stays out of the log, whole and in part
            msg = msg.replace(self.token, '<token>')
        m = re.match(r'HTTP (\d{3})', msg)
        status = int(m.group(1)) if m else 0
        if status in (401, 403):
            self.off = True  # not this token's memory: asking again only knocks on a closed door
        # a redirect is a refusal too: the token is not carried to another address
        refused = 300 <= status < 500 and status not in (408, 429)
        self.retry_at = now + (RETRY_REFUSED if refused else RETRY)
        self._say(msg[:120] + (', off until the dashboard restarts' if self.off else ''))

    def _may(self, now):
        if self.retry_at - now > RETRY_REFUSED:  # the clock was set back: the pause would last until it caught up
            self.retry_at = 0.0
        return not self.off and now >= self.retry_at

    def pull(self, now=None, fresh=FRESH):
        """Her memory on the server as view() gives it: asked for when the one at hand is older than `fresh`
        seconds, otherwise (and while the server is away) the last one known. None before the first ever."""
        now = self.clock() if now is None else now
        with self.lock:
            st = self._look()
            last, pulled = st.get('doc'), st.get('pulled_at')
            if not self._may(now) or (pulled is not None and 0 <= now - pulled < fresh):
                return last
            auth = self._auth()
        if auth is None:
            return last
        try:
            doc = view(self._send(auth))
        except Exception as e:  # noqa: BLE001 -- an answer neither waits for this server nor fails with it
            with self.lock:
                self._failed(e, now)
            return last
        with self.lock:
            if self._keep(doc=doc, pulled_at=now):
                self.error = None
        return doc

    def push(self, memory, now=None):
        """Sends what the server does not have yet: the exchanges after the last one sent, BATCH at a time,
        and the remembered things when they changed. The number of exchanges sent."""
        now = self.clock() if now is None else now
        self.begin(memory)
        with self.lock:
            if not self._may(now):
                return 0
        sent = 0
        try:
            # one sending at a time, in this process and next to it: two at once would send the same
            # exchanges twice and could leave the server with the older list of remembered things
            with self.pushing, talk._held(f'{self.path}.push'):
                for _ in range(5):  # at most 100 exchanges a call, the rest goes with the next answer
                    n = self._push_batch(memory, now)
                    sent += n or 0
                    if n is None or n < BATCH:
                        break
        except OSError as e:  # no lock file: nothing of the state could be written either
            with self.lock:
                self._say(f'cannot write next to {self.path}: {e}')
        return sent

    def _push_batch(self, memory, now):
        """One POST: the number of exchanges it carried, None when nothing was left or it could not go."""
        with self.lock:
            if not self._may(now):
                return None
            st = self._look()
            turns, notes = pending(memory.all(), st)[:BATCH], memory.notes()
            key = hashlib.sha256(json.dumps(notes, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            had = st.get('notes_sent')
            if not turns and (key == had or (had is None and not notes)):  # nothing new; never an empty POST
                return None
            auth = self._auth()
        if auth is None:
            return None
        try:
            self._send(auth, 'POST', body(turns, notes))
        except Exception as e:  # noqa: BLE001 -- the journal keeps them: they go with a later answer
            with self.lock:
                self._failed(e, now)
            return None
        with self.lock:
            changes = {'notes_sent': key}
            if turns:  # sent_until never goes back: after the clock did, the mark alone says where she is
                changes.update(sent_mark=mark(turns[-1]), sent_until=max([st.get('sent_until') or 0] + [e['at'] for e in turns]))
            if self._keep(**changes):
                self.error = None
        return len(turns)

    def status(self):
        """For `piwnica-dashboard talk --memory`: what the link has and what troubles it."""
        with self.lock:
            st = self._look()
            doc = st.get('doc') or {}
            return {'url': self.url, 'token': (self.token or read_token(self.token_file)) is not None,
                    'pulled_at': st.get('pulled_at'), 'sent_until': st.get('sent_until'),
                    'persona': len(doc.get('persona') or ''), 'lessons': len(doc.get('lessons') or ()),
                    'summaries': len(doc.get('summaries') or ()), 'recent': len(doc.get('recent') or ()),
                    'error': self.error}
