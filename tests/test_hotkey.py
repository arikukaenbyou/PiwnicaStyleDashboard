"""hotkey.py: one key that is held. The logic against a made-up keyboard, the X side on an invisible server of its own."""
import os
import queue
import shutil
import subprocess
import threading
import time
import unittest
from unittest import mock

from piwnica_dashboard import hotkey

Q, ESC = 24, 9


class FakeKeys:
    """Hands out the events a test puts in; `busy` = another program has the key."""

    def __init__(self):
        self.fd, self.inp = os.pipe()
        self.line, self.calls, self.held, self.busy, self.closed = queue.Queue(), [], set(), False, threading.Event()

    def send(self, *events):
        for e in events:
            self.line.put(e)
        os.write(self.inp, b'.')

    def events(self):
        if hotkey.select.select([self.fd], [], [], 0)[0]:  # before the line: what comes meanwhile rings again
            os.read(self.fd, 4096)
        while not self.line.empty():
            e = self.line.get()
            if isinstance(e, Exception):
                raise e
            yield e

    def code(self, name):
        return {'q': Q, 'Escape': ESC}[name]

    def grab(self, mask, code):
        self.calls.append(('grab', mask, code))
        return not self.busy

    def ungrab(self):
        self.calls.append(('ungrab',))

    def down(self, code):
        return code in self.held

    def close(self):
        self.closed.set()


class TestNames(unittest.TestCase):
    def test_a_key_as_xfce_writes_it(self):
        self.assertEqual(hotkey.parse('<Super>q'), (64, 'q'))
        self.assertEqual(hotkey.parse('<Primary><Alt>F5'), (12, 'F5'))
        self.assertEqual(hotkey.parse('<Shift><Super>Q'), (65, 'q'))
        self.assertEqual(hotkey.parse('Pause'), (0, 'Pause'))
        for bad in ('', '<Super>', '<Hyperdrive>q', '<Super', 'q>'):
            with self.assertRaises(ValueError, msg=bad):
                hotkey.parse(bad)

    def test_a_key_for_reading(self):
        self.assertEqual([hotkey.pretty(k) for k in ('<Super>q', '<Primary><Alt>F5', 'Pause')],
                         ['Super+Q', 'Primary+Alt+F5', 'Pause'])


class TestHeldKey(unittest.TestCase):
    def setUp(self):
        self.keys, self.got, self.logged = FakeKeys(), queue.Queue(), []
        self.k = hotkey.HeldKey(*(lambda w=w: self.got.put(w) for w in ('press', 'release', 'cancel')),
                                log=self.logged.append, connect=lambda: self.keys)
        self.addCleanup(self.k.close)

    def until(self, ok):
        end = time.time() + 5
        while not ok() and time.time() < end:
            time.sleep(0.005)
        self.assertTrue(ok())

    def listen(self, key='<Super>q'):
        self.k.want(key)
        self.until(lambda: self.k.held == key)

    def next(self):
        return self.got.get(timeout=5)

    def test_nothing_runs_before_a_key_is_wanted(self):
        self.k.want('')
        self.assertIsNone(self.k.thread)

    def test_a_repeating_key_is_pressed_once_and_released_once(self):
        self.listen()
        self.keys.held = {Q}
        self.keys.send((hotkey.PRESS, Q))
        self.assertEqual(self.next(), 'press')
        for _ in range(3):  # what the X server sends while a key repeats
            self.keys.send((hotkey.RELEASE, Q), (hotkey.PRESS, Q))
        self.until(self.keys.line.empty)
        self.keys.held = set()
        self.keys.send((hotkey.RELEASE, Q))
        self.assertEqual(self.next(), 'release')
        self.assertTrue(self.got.empty())

    def test_esc_drops_it_and_the_release_after_it_says_nothing(self):
        self.listen()
        self.keys.send((hotkey.PRESS, ESC), (hotkey.PRESS, Q), (hotkey.PRESS, ESC), (hotkey.RELEASE, Q), (hotkey.PRESS, Q))
        self.assertEqual([self.next() for _ in range(3)], ['press', 'cancel', 'press'])

    def test_given_back_while_it_is_down(self):
        self.listen()
        self.keys.send((hotkey.PRESS, Q))
        self.assertEqual(self.next(), 'press')
        self.k.want('')
        self.assertEqual(self.next(), 'cancel')
        self.until(lambda: self.k.held == '')
        self.assertEqual(self.keys.calls[-1], ('ungrab',))

    def test_a_key_somebody_else_has_is_tried_again(self):
        self.keys.busy = True
        with mock.patch.object(hotkey, 'RETRY', 0.02):
            self.listen()
            self.until(lambda: self.keys.calls.count(('grab', 64, Q)) > 2)
            self.assertEqual(self.k.error, 'skrót Super+Q zajmuje już inny program')
            self.assertEqual(len(self.logged), 1)
            self.keys.busy = False
            self.until(lambda: self.k.error is None)

    def test_another_keyboard_layout_takes_the_key_again(self):
        self.listen()
        self.keys.send((hotkey.MAPPING, 0))
        self.until(lambda: self.keys.calls.count(('grab', 64, Q)) == 2)
        self.assertEqual(self.k.held, '<Super>q')
        self.keys.send((hotkey.MAPPING, hotkey.BUTTONS))  # the mouse is none of its business
        self.until(self.keys.line.empty)
        self.assertEqual(self.keys.calls.count(('grab', 64, Q)), 2)

    def test_another_layout_in_the_middle_of_a_sentence_waits_for_its_end(self):
        self.listen()
        self.keys.held = {Q}
        self.keys.send((hotkey.PRESS, Q), (hotkey.MAPPING, 0))
        self.assertEqual(self.next(), 'press')
        self.until(lambda: self.k.moved)
        self.keys.held = set()
        self.keys.send((hotkey.RELEASE, Q))
        self.assertEqual(self.next(), 'release')
        self.until(lambda: self.keys.calls.count(('grab', 64, Q)) == 2)

    def test_the_x_server_gone_ends_it_without_a_noise(self):
        self.listen()
        self.keys.send((hotkey.PRESS, Q), ConnectionError('koniec'))
        self.assertEqual([self.next(), self.next()], ['press', 'cancel'])
        self.assertTrue(self.keys.closed.wait(5))
        self.assertEqual(self.k.error, 'koniec')

    def test_no_x_server_at_all(self):
        def nobody():
            raise ConnectionError('nie ma')
        k = hotkey.HeldKey(None, None, None, log=self.logged.append, connect=nobody)
        k.want('<Super>q')
        k.thread.join(5)
        self.assertEqual(k.error, 'nie ma')


@unittest.skipUnless(shutil.which('Xvfb') and shutil.which('xdotool'), 'Xvfb or xdotool not installed')
class TestOnAnXServer(unittest.TestCase):
    """The real requests, on an X server nobody sees: never the desktop these tests run on."""

    def setUp(self):
        out, inp = os.pipe()
        self.x = subprocess.Popen(['Xvfb', '-displayfd', str(inp), '-nolisten', 'tcp', '-screen', '0', '320x200x24'],
                                  pass_fds=[inp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(inp)
        self.addCleanup(self.x.wait)
        self.addCleanup(self.x.terminate)
        with os.fdopen(out) as f:
            n = f.readline().strip()
        if not n:
            self.skipTest('Xvfb did not start')
        self.display = f':{n}'
        self.got = queue.Queue()

    def listen(self, key):
        k = hotkey.HeldKey(*(lambda w=w: self.got.put(w) for w in ('press', 'release', 'cancel')),
                           log=lambda s: None, connect=lambda: hotkey.Keys(self.display))
        self.addCleanup(k.close)
        k.want(key)
        end = time.time() + 5
        while k.held != key and time.time() < end:
            time.sleep(0.005)
        time.sleep(0.05)
        return k

    def keys(self, *args):
        subprocess.run(['xdotool', *args], env=dict(os.environ, DISPLAY=self.display), check=True, timeout=5)

    def test_hold_repeat_and_let_go(self):
        k = self.listen('<Super>q')
        self.assertIsNone(k.error)
        self.keys('key', 'q')  # without Super it is a letter like any other
        self.keys('keydown', 'super', 'keydown', 'q')
        self.assertEqual(self.got.get(timeout=5), 'press')
        time.sleep(1)  # the server repeats a held key after 0.66 s at the latest
        self.assertTrue(self.got.empty())
        self.keys('keyup', 'super', 'keyup', 'q')  # the order does not matter
        self.assertEqual(self.got.get(timeout=5), 'release')
        self.assertTrue(self.got.empty())

    def test_num_lock_does_not_matter_and_esc_cancels(self):
        self.listen('<Super>q')
        self.keys('key', 'Num_Lock', 'keydown', 'super', 'keydown', 'q', 'key', 'Escape', 'keyup', 'q', 'keyup', 'super')
        self.assertEqual([self.got.get(timeout=5), self.got.get(timeout=5)], ['press', 'cancel'])

    def test_a_changed_keyboard_does_not_cut_the_sentence_off(self):
        k = self.listen('<Super>q')
        self.keys('keydown', 'super', 'keydown', 'q')
        self.assertEqual(self.got.get(timeout=5), 'press')
        self.keys('key', 'U017C')  # xdotool gives a spare key a new meaning for it
        self.keys('keyup', 'q', 'keyup', 'super')
        self.assertEqual(self.got.get(timeout=5), 'release')
        self.assertTrue(self.got.empty())
        self.assertIsNone(k.error)

    def test_two_want_the_same_key(self):
        first = self.listen('<Super>q')
        second = self.listen('<Super>q')
        self.assertIsNone(first.error)
        self.assertEqual(second.error, 'skrót Super+Q zajmuje już inny program')
        self.assertEqual(self.listen('<Super>NieMa').error, "nie ma klawisza 'NieMa'")


if __name__ == '__main__':
    unittest.main()
