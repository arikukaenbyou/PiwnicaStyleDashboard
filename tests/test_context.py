"""What the owner is doing now: the program in front, the project in hand and the sentence in the question."""
import subprocess
import unittest
from types import SimpleNamespace

from piwnica_dashboard import context


def xprop(active, props):
    """subprocess.run for xprop: the root's active window line and {property: line} of that window."""
    calls = []

    def run(cmd, **_kw):
        calls.append(cmd)
        return SimpleNamespace(stdout=active if cmd[1] == '-root' else props.get(cmd[-1], ''))
    run.calls = calls
    return run


ACTIVE = '_NET_ACTIVE_WINDOW(WINDOW): window id # 0x640028f, 0x0\n'  # xfwm4 puts a second value there


class TestActiveProp(unittest.TestCase):
    def test_the_first_window_id_counts(self):
        run = xprop(ACTIVE, {'_NET_WM_STATE': '_NET_WM_STATE(ATOM) = _NET_WM_STATE_FULLSCREEN\n'})
        self.assertIn('FULLSCREEN', context.active_prop('_NET_WM_STATE', run))
        self.assertEqual(run.calls[1], ['xprop', '-id', '0x640028f', '_NET_WM_STATE'])

    def test_no_window(self):
        self.assertEqual(context.active_prop('_NET_WM_STATE', xprop('_NET_ACTIVE_WINDOW(WINDOW): window id # 0x0, 0x0\n', {})), '')


class TestFrontApp(unittest.TestCase):
    def app(self, cls, active=ACTIVE):
        return context.front_app(xprop(active, {'WM_CLASS': cls}))

    def test_known_unknown_and_desktop(self):
        self.assertEqual(self.app('WM_CLASS(STRING) = "code", "Code"\n'), 'VS Code')
        self.assertEqual(self.app('WM_CLASS(STRING) = "com.t3tools.t3code", "com.t3tools.T3Code"\n'), 'T3 Code')
        self.assertEqual(self.app('WM_CLASS(STRING) = "hardinfo2", "Hardinfo2"\n'), 'Hardinfo2')
        self.assertIsNone(self.app('WM_CLASS(STRING) = "xfdesktop", "Xfdesktop"\n'))
        self.assertIsNone(self.app('WM_CLASS:  not found.\n'))

    def test_only_the_class_is_read(self):
        run = xprop(ACTIVE, {'WM_CLASS': 'WM_CLASS(STRING) = "code", "Code"\n'})
        context.front_app(run)
        self.assertEqual(run.calls, [['xprop', '-root', '_NET_ACTIVE_WINDOW'], ['xprop', '-id', '0x640028f', 'WM_CLASS']])

    def test_no_window_and_no_xprop(self):
        self.assertIsNone(self.app('', active='_NET_ACTIVE_WINDOW(WINDOW): window id # 0x0, 0x0\n'))

        def missing(*_a, **_kw):
            raise FileNotFoundError('xprop')

        def slow(*_a, **_kw):
            raise subprocess.TimeoutExpired('xprop', 1)
        self.assertIsNone(context.front_app(missing))
        self.assertIsNone(context.front_app(slow))

        def odd(*_a, **_kw):
            raise UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte')
        self.assertIsNone(context.front_app(odd))


class TestSentence(unittest.TestCase):
    def test_threads_in_polish(self):
        self.assertEqual([context.threads(n) for n in (1, 3, 5, 12, 22)],
                         ['pracuje 1 wątek', 'pracują 3 wątki', 'pracuje 5 wątków', 'pracuje 12 wątków', 'pracują 22 wątki'])

    def test_one_sentence_the_most_telling_one(self):
        here = {'project': 'Piwnica', 'path': '/r'}
        say = context.sentence
        self.assertEqual(say('t3', True, here, 3, 'VS Code', True), 'Grasz, więc krótko.')
        self.assertEqual(say('t3', True, here, 3, 'VS Code'), 'Jesteś przy „Piwnica”, więc to najpierw.')
        self.assertEqual(say('task', False, here, 3, 'VS Code'), 'W T3 już pracują 3 wątki.')
        self.assertEqual(say('t3', False, here, 3, 'VS Code'), 'Przerywam na chwilę (VS Code).')
        self.assertEqual(say('t3', False, here, 3, 'T3 Code'), '')
        self.assertEqual(say('due', False), '')

    def test_same_project_by_path_then_by_name(self):
        here = {'project': 'Piwnica', 'path': '/repos/piwnica/'}
        self.assertTrue(context.same_project(here, '/repos/piwnica', 'x'))
        self.assertFalse(context.same_project(here, '/repos/luneta', 'Piwnica'))
        self.assertTrue(context.same_project({'project': 'Piwnica', 'path': ''}, '', 'Piwnica'))
        self.assertFalse(context.same_project(None, '/repos/piwnica', 'Piwnica'))


if __name__ == '__main__':
    unittest.main()
