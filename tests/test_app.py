"""app.py's timers; no window is opened here."""
import contextlib
import io
import unittest

try:
    from piwnica_dashboard import app
except ImportError:  # no python-gobject
    app = None


@unittest.skipIf(app is None, 'python-gobject not installed')
class TestSteady(unittest.TestCase):
    def test_a_timer_outlives_an_exception_and_logs_it_once(self):
        trouble = [ValueError('bad'), ValueError('bad'), None, ValueError('bad')]

        def fn():
            e = trouble.pop(0)
            if e:
                raise e
        run, out = app.steady(fn, 'anvil'), io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual([run() for _ in range(4)], [True] * 4)
        self.assertEqual(out.getvalue().splitlines(), ['piwnica-dashboard: anvil failed: ValueError: bad'] * 2)


if __name__ == '__main__':
    unittest.main()
