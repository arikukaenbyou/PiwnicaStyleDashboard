"""Background polling for slow sources (network APIs, NFS): the GTK loop only ever reads the last result.

A Poller runs its function in a daemon thread at most every `interval` seconds and never starts a
second run while one is still busy -- a hung NFS server or a dead API host costs one stuck thread,
not a frozen desktop.
"""
import hashlib
import http.client
import json
import ssl
import threading
import time
import urllib.parse


class Poller:
    def __init__(self, fn, interval, background=True, clock=time.time):
        self.fn, self.interval, self.background, self.clock = fn, interval, background, clock
        self.value, self.error, self.at = None, None, None
        self.started = -1e18
        self.busy = False
        self.fails = 0  # consecutive failed runs, for callers that back off

    def poll(self):
        """Start a run when one is due; returns self (value / error / at / busy)."""
        now = self.clock()
        if not self.busy and now - self.started >= self.interval:
            self.started, self.busy = now, True
            if self.background:
                threading.Thread(target=self._run, daemon=True).start()
            else:
                self._run()
        return self

    def stuck(self, limit):
        """Busy for longer than `limit` seconds (e.g. a hung NFS mount)."""
        return self.busy and self.clock() - self.started > limit

    def _run(self):
        try:
            self.value, self.error = self.fn(), None
            self.at = self.clock()  # age of the data: a failed run keeps the time of the last good one
            self.fails = 0
        except Exception as e:  # noqa: BLE001 -- shown in the panel, retried next interval
            self.error = f'{type(e).__name__}: {e}'[:120]
            self.fails += 1
        finally:
            self.busy = False


def fingerprint(der):
    return hashlib.sha256(der).hexdigest()


def norm_fp(fp):
    return (fp or '').replace(':', '').strip().lower()


def get_json(url, headers=None, pin=None, timeout=5):
    """GET a JSON document. https with `pin` (sha256 of the server certificate, as openssl prints it):
    the self-signed certificate is accepted only when its fingerprint matches; without a pin the usual
    CA verification applies."""
    return send_json(url, headers, pin, timeout)


def _read(r, max_bytes=None, total=None, sock=None):
    """The body of a response, within the bounds send_json describes. `sock` is the socket it comes
    through: with it no single read waits past the end of `total` (its own limit bounds one read, so a
    body that stops halfway would hold the caller that much longer)."""
    if max_bytes is None and total is None:
        return r.read()
    end = None if total is None else time.monotonic() + total
    late = OSError(f'the answer took longer than {total:g} s') if total is not None else None
    wait = sock.gettimeout() if sock is not None else None
    parts, size = [], 0
    while not r.isclosed():
        cut = False  # the read below is bounded by what is left of `total`, not by the socket's own limit
        if end is not None:
            left = end - time.monotonic()
            if left <= 0:
                raise late
            cut = sock is not None and (wait is None or left < wait)
            if cut:
                sock.settimeout(left)
        try:
            part = r.read1(65536)  # what has come so far: the checks run between two reads
        except TimeoutError:
            if cut:
                raise late from None
            raise
        if not part:
            break
        size += len(part)
        if max_bytes is not None and size > max_bytes:
            raise OSError(f'the answer is longer than {max_bytes} bytes')
        parts.append(part)
    return b''.join(parts)


def send_json(url, headers=None, pin=None, timeout=5, method='GET', body=None, max_bytes=None, total=None):
    """get_json for any method: `body` (a document) goes as JSON. The answer's document; None for an answer
    to anything but a GET that is empty or is no JSON (nothing is read from it). Every status but 2xx is
    an error, "HTTP <status>" with the server's own reason, whatever became of the page that came with
    it: a redirect is not followed (a token stays with the address it was meant for) and is not taken
    for "done" either.
    `max_bytes` and `total` (seconds) bound the size of the answer and the time its body may take, for a
    caller somebody waits on; `timeout` alone only bounds each single read."""
    u = urllib.parse.urlsplit(url)
    path = (u.path or '/') + (f'?{u.query}' if u.query else '')
    if u.scheme == 'https':
        if pin:
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        else:
            ctx = ssl.create_default_context()
        conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ctx)
        conn.connect()
        if pin and fingerprint(conn.sock.getpeercert(True)) != norm_fp(pin):
            conn.close()
            raise ssl.SSLError(f'certificate of {u.hostname} does not match the pinned fingerprint')
    else:
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        headers = dict(headers or {}, Accept='application/json')
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
            headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=data, headers=headers)
        sock = conn.sock  # the connection lets go of it once an answer that closes it has begun
        r = conn.getresponse()
        ok = 200 <= r.status < 300
        try:
            answer = _read(r, max_bytes, total, sock)
        except (OSError, http.client.HTTPException):  # too long, too slow, or broken off halfway
            if ok:
                raise
            answer = b''  # the status is the trouble to tell
        if not ok:
            try:
                msg = json.loads(answer).get('message') or json.loads(answer).get('error')
            except (ValueError, AttributeError):
                msg = None
            raise OSError(f'HTTP {r.status}' + (f' {msg}' if msg else ''))
        if method == 'GET':
            return json.loads(answer)
        try:
            return json.loads(answer) if answer.strip() else None
        except ValueError:
            return None
    finally:
        conn.close()
