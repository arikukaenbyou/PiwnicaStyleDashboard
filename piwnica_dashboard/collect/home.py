"""The lights of the home, from Home Assistant, for Wise One: what they are called, in which room, on or off --
and one of them switched, turn(), when the owner asked for it (actions.py).

Nothing polls: look() asks when the owner has written to her, at most every FRESH seconds, from the answering
thread. Lights only: other entities are not read, and turn() refuses an id that is not one light's own
("all" is none), and calls nothing but light/turn_on and light/turn_off. Nothing in Home Assistant is set up or
changed from here.
"""
import http.client
import os
import re
import socket
import threading
import time

from .poll import send_json

LIGHT = re.compile(r'light\.[a-z0-9_]+')
FRESH = 20  # s an answer of Home Assistant is good for
STALE = 120  # s after which an old answer is not good enough to speak or act on while a new one is fetched
PAUSE = 60  # s without asking after it failed: her answers must not wait for a house that is away
MAX_LIGHTS = 80
CHECKS = (0.4, 0.8, 1.5)  # s before each look whether the light has followed
AGAIN = 8  # s within which a light that did not follow is told once more: radio loses an order now and then
TEMPLATE = ("{% set ns = namespace(out=[]) %}{% for s in states.light %}{% set ns.out = ns.out + [{'id': s.entity_id, "
            "'name': s.name, 'area': area_name(s.entity_id), 'state': s.state}] %}{% endfor %}{{ ns.out | tojson }}")


def read_token(path):
    """The long-lived access token in the file, None without one. A text that cannot stand in a header is none
    either: the error about it would show it."""
    try:
        with open(os.path.expanduser(path or ''), encoding='utf-8') as f:
            token = f.read().strip()
    except (OSError, ValueError):
        return None
    return token if re.fullmatch(r'[!-~]+', token) else None


def view(doc):
    """[{'id', 'name', 'area', 'state'}] out of the template's answer, by room and name. 'state' is 'on', 'off' or
    None (Home Assistant cannot reach it). Raises OSError for anything but a list."""
    if not isinstance(doc, list):
        raise OSError('no list of lights in the answer')
    out = []
    for d in doc:
        if isinstance(d, dict) and isinstance(d.get('id'), str) and LIGHT.fullmatch(d['id']):
            name, area = (d.get(k) if isinstance(d.get(k), str) else '' for k in ('name', 'area'))
            out.append({'id': d['id'], 'name': name.strip() or d['id'], 'area': area.strip(),
                        'state': d['state'] if d.get('state') in ('on', 'off') else None})
    return sorted(out, key=lambda x: (x['area'] == '', x['area'], x['name'], x['id']))[:MAX_LIGHTS]


def _why(e):
    return (str(e) if str(e).startswith('HTTP ') else f'{type(e).__name__}: {e}')[:120]


class Lights:
    def __init__(self, url, token_file, send=send_json, clock=time.time, sleep=time.sleep):
        self.url, self.token_file = (url or '').rstrip('/'), token_file
        self.send, self.clock, self.sleep = send, clock, sleep
        self.items, self.error = [], None  # what is known, without asking
        self.next, self.at = 0.0, None  # when to ask again, when the last good answer came
        self._lock = threading.Lock()
        self._refreshing = False

    @classmethod
    def from_config(cls, sec):
        """None when [wise_one] ha_url is empty."""
        return cls(sec['ha_url'], sec.get('ha_token_file')) if sec.get('ha_url') else None

    def _ask(self, method, path, body=None):
        token = read_token(self.token_file)
        if not token:
            raise OSError('no token')
        return self.send(self.url + path, headers={'Authorization': f'Bearer {token}'}, timeout=3, method=method, body=body,
                         max_bytes=1 << 20, total=4)

    def look(self):
        """Asks Home Assistant when what is known is old. May take a few seconds: never from the main loop."""
        now = self.clock()
        if now < self.next:
            return
        try:
            self.items, self.error = view(self._ask('POST', '/api/template', {'template': TEMPLATE})), None
            self.next, self.at = now + FRESH, now
        except (OSError, ValueError, http.client.HTTPException) as e:
            self.items, self.error = [], _why(e)
            self.next = now + PAUSE

    def look_async(self):
        """look(), without the wait when what is known is at most STALE seconds old: then it is renewed in the
        background, for the next sentence."""
        now = self.clock()
        if now < self.next:
            return
        if self.at is None or not self.items or now - self.at > STALE:
            self.look()
            return
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        def _bg():
            try:
                self.look()
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_bg, name='wise-one-lights', daemon=True).start()

    def turn(self, light, on):
        """Switches one light: {'ok': True} once Home Assistant says it is so; else {'error'} -- with 'sent' when the
        order went out and the light has not followed, or nobody knows. One that is there and did not follow is told
        a second time: on twice is still on."""
        if not isinstance(light, str) or not LIGHT.fullmatch(light):
            return {'error': 'to nie jest światło'}
        t0 = self.clock()
        r = self._turn(light, on)
        if r.pop('ignored', False) and self.clock() - t0 < AGAIN:
            r = self._turn(light, on)
            r.pop('ignored', None)
            if 'ok' not in r:
                r['sent'] = True  # the first order did go out, whatever became of the second
        return r

    def _turn(self, light, on):
        want, state = 'on' if on else 'off', None
        if not read_token(self.token_file):
            return {'error': 'no token'}
        try:
            self._ask('POST', f'/api/services/light/{"turn_on" if on else "turn_off"}', {'entity_id': light})
        except (ConnectionRefusedError, socket.gaierror) as e:  # it never got there
            return {'error': _why(e)}
        except (OSError, ValueError, http.client.HTTPException) as e:
            why = _why(e)
            self.next, self.at = 0.0, None
            return {'error': why} if why.startswith('HTTP 4') else {'error': why, 'sent': True}
        self.next, self.at = 0.0, None  # what was known is old now: the next question waits for a fresh look
        for wait in CHECKS:
            self.sleep(wait)
            try:
                doc = self._ask('GET', f'/api/states/{light}')
            except (OSError, ValueError, http.client.HTTPException) as e:
                return {'error': _why(e), 'sent': True}
            state = doc.get('state') if isinstance(doc, dict) else None
            if state == want:
                return {'ok': True}
        return {'error': f'Home Assistant podaje stan „{str(state)[:20]}”', 'sent': True, 'ignored': state in ('on', 'off')}
