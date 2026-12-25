"""What is in front of the owner: xprop's answers about the window that has the focus."""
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


if __name__ == '__main__':
    unittest.main()
