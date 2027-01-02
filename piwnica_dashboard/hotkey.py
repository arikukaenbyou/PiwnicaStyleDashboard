"""One global key that is held down (X11): told when it goes down and when it is let go again. A desktop's own
shortcuts only start a command at the press, so the microphone (mic.py) needs its own.

libxcb through ctypes, on a connection of its own in a thread of its own: Xlib's error handler belongs to GTK, and
a key that another program already has must be an answer here, not an error there. The thread sleeps until the
X server has something to say. No GTK.
"""
import ctypes
import os
import select
import struct
import threading

MODS = {'shift': 1, 'control': 4, 'ctrl': 4, 'primary': 4, 'alt': 8, 'mod1': 8, 'super': 64, 'mod4': 64}
LOCKS = (0, 2, 16, 18)  # Caps Lock and Num Lock must not matter: the key is taken with each of them
PRESS, RELEASE, MAPPING = 2, 3, 34  # X11 core events
BUTTONS = 2  # a MAPPING about the mouse
RETRY = 30  # s until a key that somebody else has is tried again


def parse(key):
    """'<Super>q', as GTK and XFCE write it -> (modifier mask, 'q'). ValueError when it is none."""
    rest, mask = str(key).strip(), 0
    while rest.startswith('<') and '>' in rest:
        name, rest = rest[1:].split('>', 1)
        if name.strip().lower() not in MODS:
            raise ValueError(f'nie znam modyfikatora <{name}>')
        mask |= MODS[name.strip().lower()]
    if not rest or '<' in rest or '>' in rest:
        raise ValueError(f'to nie jest skrót: {key!r}')
    return mask, rest.lower() if len(rest) == 1 else rest


def pretty(key):
    """'<Super>q' -> 'Super+Q'."""
    parts = str(key).strip().replace('<', '').split('>')
    return '+'.join(p[:1].upper() + p[1:] for p in parts if p)


class _Cookie(ctypes.Structure):
    _fields_ = [('sequence', ctypes.c_uint)]


class _Roots(ctypes.Structure):  # xcb_screen_iterator_t
    _fields_ = [('data', ctypes.c_void_p), ('rem', ctypes.c_int), ('index', ctypes.c_int)]


class Keys:
    """The few X requests this takes. Used from one thread."""

    def __init__(self, display=None):
        try:
            x, self.free = ctypes.CDLL('libxcb.so.1'), ctypes.CDLL(None).free
            self.keysym = ctypes.CDLL('libX11.so.6').XStringToKeysym  # a table, needs no display
        except OSError as e:
            raise ConnectionError(f'brak biblioteki X: {e}') from e
        self.free.argtypes = [ctypes.c_void_p]
        self.keysym.argtypes, self.keysym.restype = [ctypes.c_char_p], ctypes.c_ulong
        ptr, u8, u16, u32 = ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint32
        for name, result, args in (
                ('connect', ptr, [ctypes.c_char_p, ptr]), ('disconnect', None, [ptr]),
                ('connection_has_error', ctypes.c_int, [ptr]), ('get_file_descriptor', ctypes.c_int, [ptr]),
                ('get_setup', ptr, [ptr]), ('setup_roots_iterator', _Roots, [ptr]), ('flush', ctypes.c_int, [ptr]),
                ('poll_for_event', ptr, [ptr]), ('request_check', ptr, [ptr, _Cookie]),
                ('grab_key_checked', _Cookie, [ptr, u8, u32, u16, u8, u8, u8]),
                ('ungrab_key_checked', _Cookie, [ptr, u8, u32, u16]),
                ('query_keymap', _Cookie, [ptr]), ('query_keymap_reply', ptr, [ptr, _Cookie, ptr]),
                ('get_keyboard_mapping', _Cookie, [ptr, u8, u8]), ('get_keyboard_mapping_reply', ptr, [ptr, _Cookie, ptr])):
            fn = getattr(x, f'xcb_{name}')
            fn.restype, fn.argtypes = result, args
        self.x, self.taken = x, []
        self.c = x.xcb_connect(display.encode() if display else None, None)  # never NULL, also when it failed
        if x.xcb_connection_has_error(self.c):
            x.xcb_disconnect(self.c)
            raise ConnectionError('nie ma połączenia z serwerem X')
        setup = x.xcb_get_setup(self.c)
        self.first, self.last = ctypes.string_at(setup + 34, 2)
        self.root = ctypes.c_uint32.from_address(x.xcb_setup_roots_iterator(setup).data).value
        self.fd = x.xcb_get_file_descriptor(self.c)

    def _reply(self, p, size):
        """`size` bytes of a reply (called with its 32-byte head) and the reply given back."""
        if not p:
            raise ConnectionError('serwer X nie odpowiada')
        try:
            return ctypes.string_at(p, size(ctypes.string_at(p, 32)))
        finally:
            self.free(p)

    def code(self, name):
        """The keycode that gives the key called `name`. ValueError when this keyboard has none."""
        sym = self.keysym(name.encode())
        n = self.last - self.first + 1
        if sym:
            p = self.x.xcb_get_keyboard_mapping_reply(self.c, self.x.xcb_get_keyboard_mapping(self.c, self.first, n), None)
            doc = self._reply(p, lambda head: 32 + 4 * struct.unpack_from('=I', head, 4)[0])
            per, syms = doc[1], struct.unpack_from(f'={(len(doc) - 32) // 4}I', doc, 32)
            for column in range(per):  # a key that gives it unshifted comes first
                for i in range(n):
                    if syms[i * per + column] == sym:
                        return self.first + i
        raise ValueError(f'nie ma klawisza {name!r}')

    def grab(self, mask, code):
        """True when the key is ours now, False when another program has it."""
        for lock in LOCKS:  # owner_events 0, both devices asynchronous: nothing else on the desktop stops
            if self._failed(self.x.xcb_grab_key_checked(self.c, 0, self.root, mask | lock, code, 1, 1)):
                self.ungrab()
                return False
            self.taken.append((mask | lock, code))
        return True

    def ungrab(self):
        for mods, code in self.taken:
            self._failed(self.x.xcb_ungrab_key_checked(self.c, code, self.root, mods))
        self.taken = []

    def _failed(self, cookie):
        err = self.x.xcb_request_check(self.c, cookie)
        if err:
            self.free(err)
        return bool(err)

    def down(self, code):
        """Is the key held right now?"""
        keys = self._reply(self.x.xcb_query_keymap_reply(self.c, self.x.xcb_query_keymap(self.c), None), lambda _head: 40)[8:]
        return bool(keys[code // 8] & (1 << code % 8))

    def events(self):
        """(kind, keycode) of what has come in, without waiting; for MAPPING (kind, what has changed)."""
        self.x.xcb_flush(self.c)
        while p := self.x.xcb_poll_for_event(self.c):
            doc = ctypes.string_at(p, 5)
            self.free(p)
            kind = doc[0] & 0x7f
            yield kind, doc[4 if kind == MAPPING else 1]
        if self.x.xcb_connection_has_error(self.c):
            raise ConnectionError('serwer X zamknął połączenie')

    def close(self):
        self.x.xcb_disconnect(self.c)  # lets go of the keys too


class HeldKey:
    """press() once when the key goes down, release() once when it comes up, cancel() instead of release() when Esc
    is hit meanwhile or the key is given back while it is down. All three are called from the thread here."""

    def __init__(self, press, release, cancel, log=print, connect=Keys):
        self.press, self.release, self.cancel = press, release, cancel
        self.log, self.connect = log, connect
        self.wanted = self.held = ''
        self.error, self.keys, self.key_code, self.esc, self.is_down = None, None, None, None, False
        self.moved = False  # another keyboard layout: the same key may have another code now
        self.closed = False
        self.lock = threading.Lock()
        self.thread, self.bell = None, None  # the bell: a pipe that wakes the thread

    def want(self, key):
        """The key to listen to from now on, '' = none (every other program gets it again). Waits for nothing."""
        with self.lock:
            if self.closed or key == self.wanted:
                return
            self.wanted = key
            if self.thread is None:
                self.bell = os.pipe()
                self.thread = threading.Thread(target=self._run, name='hotkey', daemon=True)
                self.thread.start()
            else:
                os.write(self.bell[1], b'.')

    def close(self):
        with self.lock:
            self.closed = True
            if self.thread is not None:
                os.write(self.bell[1], b'.')

    def _run(self):
        try:
            self.keys = self.connect()
            while not self.closed:
                self._settle()
                for kind, code in self.keys.events():
                    self._event(kind, code)
                if self.moved and not self.is_down:  # not in the middle of a sentence
                    self.moved, self.held = False, None
                if self.held == self.wanted:  # else it is taken again right away
                    self._wait()
        except (ConnectionError, OSError) as e:
            self._trouble(str(e))
        finally:
            self._let_go()
            if self.keys is not None:
                self.keys.close()

    def _wait(self):
        ready, _, _ = select.select([self.keys.fd, self.bell[0]], [], [], RETRY if self.error else None)
        if self.bell[0] in ready:
            os.read(self.bell[0], 4096)

    def _settle(self):
        """The key that is wanted is the one that is held, or `error` says why not."""
        wanted = self.wanted
        if wanted == self.held and not self.error:
            return
        self._let_go()
        self.keys.ungrab()
        self.held, error = wanted, None
        if wanted:
            try:
                mask, name = parse(wanted)
                self.key_code, self.esc = self.keys.code(name), self.keys.code('Escape')
                if not self.keys.grab(mask, self.key_code):
                    error = f'skrót {pretty(wanted)} zajmuje już inny program'
            except ValueError as e:
                error = str(e)
        self._trouble(error)

    def _let_go(self):
        if self.is_down:
            self.is_down = False
            self.cancel()

    def _event(self, kind, code):
        if kind == MAPPING:
            self.moved = self.moved or code != BUTTONS
        elif kind == PRESS and code == self.key_code and not self.is_down and not self.error:
            self.is_down = True
            self.press()
        elif kind == PRESS and code == self.esc:
            self._let_go()
        elif kind == RELEASE and code == self.key_code and self.is_down and not self.keys.down(code):
            self.is_down = False  # a key that repeats is "released" all the time, but it stays down
            self.release()

    def _trouble(self, what):
        if what and what != self.error:
            self.log(f'piwnica-dashboard: hotkey: {what}')
        self.error = what
