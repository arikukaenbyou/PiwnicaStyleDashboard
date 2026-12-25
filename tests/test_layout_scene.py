"""Monitor choice, holdout lookup, config, panel layout around a character and the rendered
scene (pure cairo, no display needed)."""
import os
import tempfile
import unittest

import cairo
import numpy as np

from piwnica_dashboard import config
from piwnica_dashboard.collector import DemoCollector
from piwnica_dashboard.layout import layout
from piwnica_dashboard.scene import Scene, holdout_mask, load_holdout

HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE = os.path.join(HERE, '..', 'examples', 'orin', 'holdout-1200x1920.png')


def mon(name, w, h, primary=False):
    return {'name': name, 'w': w, 'h': h, 'primary': primary}


class TestConfig(unittest.TestCase):
    def test_pick_monitor(self):
        mons = [mon('DP-2', 1920, 1080, True), mon('HDMI-1', 1280, 1024), mon('DP-1', 1200, 1920)]
        self.assertEqual(config.pick_monitor(mons), 2)                      # first portrait
        self.assertEqual(config.pick_monitor(mons, 'HDMI-1'), 1)            # by name
        self.assertEqual(config.pick_monitor(mons, 'nope'), 2)              # unknown name -> auto
        self.assertEqual(config.pick_monitor(mons[:2]), 0)                  # no portrait -> primary
        self.assertEqual(config.pick_monitor([mon('A', 1920, 1080), mon('B', 2560, 1440, True)]), 1)
        self.assertIsNone(config.pick_monitor([]))

    def test_resolve_holdout(self):
        d = tempfile.mkdtemp()
        wall = os.path.join(d, 'wall.png')
        hold = os.path.join(d, 'holdout-1200x1920.png')
        for p in (wall, hold):
            open(p, 'w').close()
        self.assertEqual(config.resolve_holdout('auto', 'DP-1', 1200, 1920, wallpaper_of=lambda c: wall), hold)
        self.assertIsNone(config.resolve_holdout('auto', 'DP-1', 1920, 1080, wallpaper_of=lambda c: wall))
        self.assertIsNone(config.resolve_holdout('auto', 'DP-1', 1200, 1920, wallpaper_of=lambda c: None))
        self.assertEqual(config.resolve_holdout(d, 'DP-1', 1200, 1920), hold)
        self.assertEqual(config.resolve_holdout(hold, 'DP-1', 1, 1), hold)
        self.assertIsNone(config.resolve_holdout('', 'DP-1', 1200, 1920))

    def test_first_start_writes_template_and_user_values_win(self):
        path = os.path.join(tempfile.mkdtemp(), 'sub', 'config.toml')
        cfg = config.load(path)
        self.assertTrue(os.path.exists(path))
        self.assertEqual(cfg['display']['monitor'], 'auto')
        with open(path, 'a') as f:
            f.write('\n[extra]\nx = 1\n')
        with open(path) as f:
            txt = f.read().replace('monitor = "auto"', 'monitor = "DP-1"').replace('cpu_limit = 0', 'cpu_limit = 95')
        with open(path, 'w') as f:
            f.write(txt)
        cfg = config.load(path)
        self.assertEqual((cfg['display']['monitor'], cfg['temps']['cpu_limit'], cfg['display']['tint']), ('DP-1', 95, 0.45))


def example_mask():
    s = load_holdout(EXAMPLE, 1200, 1920)
    assert s is not None, 'examples/orin/holdout-1200x1920.png missing'
    return s, holdout_mask(s, 1200, 1920)


def overlaps(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


class TestLayout(unittest.TestCase):
    def test_example_character_keeps_all_panels_off_her(self):
        _, mask = example_mask()
        rects = layout(mask)
        self.assertTrue({'sysmon', 'df', 'sensors', 'pacman', 'updates', 'proxmox', 'claude'} <= set(rects))
        for x, y, w, h in rects.values():
            self.assertFalse(mask[y:y + h, x:x + w].any())
            self.assertTrue(0 <= x and 0 <= y and x + w <= 1200 and y + h <= 1920)
        vals = list(rects.values())
        self.assertFalse(any(overlaps(a, b) for i, a in enumerate(vals) for b in vals[i + 1:]))

    def test_corner_panels_get_lower_before_they_drop_out(self):
        mask = np.zeros((1920, 1200), bool)
        mask[960:1660, 300:900] = True   # a wide skirt: the corners above its hem are too narrow
        mask[1660:, 500:700] = True      # legs: 260 px under the hem, too low for 250 + margins
        r = layout(mask, extra=())
        self.assertEqual((r['df'][3], r['sensors'][3]), (210, 210))
        self.assertFalse(any(mask[y:y + h, x:x + w].any() for x, y, w, h in r.values()))
        self.assertEqual(layout(np.zeros((1920, 1200), bool), extra=())['df'][3], 250)  # full height when it fits
        from piwnica_dashboard.draw import Dashboard
        dash = Dashboard({'df': r['df']}, DemoCollector())
        dash.render()
        self.assertEqual(len(dash.bars), 3)  # all 3 disks still fit in the 210 px corner panel

    def test_fixed_spots_win_and_bad_ones_fall_back(self):
        _, mask = example_mask()
        auto = layout(mask)
        fixed = {'pacman': [20, 330, 300, 200],      # free: pinned
                 'claude': [500, 1200, 300, 110],    # on the character: ignored
                 'nfs': [100, 400, 300, 200],        # overlaps the pinned pacman: ignored
                 'df': [-5, 1700, 400, 200]}         # off screen: ignored
        r = layout(mask, fixed=fixed)
        self.assertEqual(r['pacman'], (20, 330, 300, 200))
        self.assertEqual(list(r)[:3], ['sysmon', 'df', 'sensors'])
        self.assertNotEqual(r['claude'], (500, 1200, 300, 110))
        self.assertNotEqual(r.get('nfs'), (100, 400, 300, 200))
        self.assertEqual(r['df'], auto['df'])
        vals = list(r.values())
        self.assertFalse(any(overlaps(a, b) for i, a in enumerate(vals) for b in vals[i + 1:]))
        self.assertFalse(any(mask[y:y + h, x:x + w].any() for x, y, w, h in vals))

    def test_fixed_layout_from_config(self):
        cfg = {'layout': {'1200x1920': {'now': [1, 2, 3, 4], 'bad': [1, 2]}}}
        self.assertEqual(config.fixed_layout(cfg, 1200, 1920), {'now': [1, 2, 3, 4]})
        self.assertEqual(config.fixed_layout(cfg, 1920, 1080), {})
        self.assertEqual(config.fixed_layout({}, 1200, 1920), {})

    def test_no_room_means_no_panel(self):
        wide = np.zeros((1920, 1200), bool)
        wide[100:, :] = True
        self.assertEqual(layout(wide), {})

    def test_landscape_monitor_without_holdout(self):
        rects = layout(np.zeros((1080, 1920), bool))
        self.assertEqual(sorted(rects), ['claude', 'df', 'luneta', 'nfs', 'pacman', 'proxmox', 'sensors', 'sysmon', 'updates'])
        vals = list(rects.values())
        self.assertFalse(any(overlaps(a, b) for i, a in enumerate(vals) for b in vals[i + 1:]))
        self.assertLessEqual(rects['sysmon'][2], 1160)
        # the pacman panel shares the right column with sensors, one margin under sysmon
        self.assertEqual(rects['pacman'][0], rects['sensors'][0])
        self.assertEqual(rects['pacman'][1], rects['sysmon'][1] + rects['sysmon'][3] + 20)

    def test_example_panels_line_up(self):
        _, mask = example_mask()
        r = layout(mask)
        right = lambda n: r[n][0] + r[n][2]  # noqa: E731
        self.assertEqual((r['sysmon'][0], r['df'][0]), (20, 20))                       # common left edge
        self.assertEqual({right('sysmon'), right('sensors'), right('pacman')}, {1180})  # common right edge
        self.assertEqual(r['pacman'][1], r['sysmon'][1] + r['sysmon'][3] + 20)          # same gap as to the edge
        # extra panels sit one margin under a panel, at the screen edge
        bottoms = {py + ph + 20 for _px, py, _pw, ph in r.values()}
        for name in ('updates', 'proxmox'):
            self.assertIn(r[name][1], bottoms)
            self.assertIn(r[name][0], (20, 1180 - r[name][2]))

    def test_only_wanted_extras(self):
        rects = layout(np.zeros((1080, 1920), bool), extra=('nfs',))
        self.assertEqual(sorted(rects), ['df', 'nfs', 'sensors', 'sysmon'])


class TestScene(unittest.TestCase):
    def render(self, scene, frames=90):
        for _ in range(frames):
            scene.tick()
        out = cairo.ImageSurface(cairo.FORMAT_ARGB32, scene.W, scene.H)
        scene.draw(cairo.Context(out))
        a = np.frombuffer(out.get_data(), np.uint8).reshape(scene.H, out.get_stride())
        return a[:, 3:scene.W * 4:4]

    def test_character_area_stays_transparent_and_panels_are_drawn(self):
        holdout, mask = example_mask()
        scene = Scene(1200, 1920, holdout=holdout, collector=DemoCollector())
        alpha = self.render(scene)
        a = np.frombuffer(holdout.get_data(), np.uint8).reshape(1920, holdout.get_stride())[:, 3:1200 * 4:4]
        # solid part of the character: nothing at all; soft edge: at most what the edge lets through
        self.assertEqual(int(alpha[a == 255].max()), 0, 'something was drawn over the character')
        edge = (a > 0) & (a < 255)
        self.assertTrue(np.all(alpha[edge] <= 255 - a[edge] + 1), 'soft edge lets through too much')
        x, y, w, h = scene.dash.rects['sysmon']
        self.assertGreater(alpha[y + 5:y + h - 5, x + 5:x + w - 5].mean(), 200, 'panel not drawn')

    def test_traces_avoid_panels_and_tint_elsewhere(self):
        scene = Scene(1200, 1920, collector=DemoCollector())
        for x, y, w, h in scene.dash.rects.values():
            for tr in scene.traces:
                for px, py in tr['poly']:
                    self.assertFalse(x <= px <= x + w and y <= py <= y + h)
        alpha = self.render(scene, 1)
        self.assertGreater(alpha[1000, 600], 100)  # tint 0.45 -> ~115

    def test_dirty_rects_cover_moving_pulses(self):
        scene = Scene(800, 600, seed=7)
        rects = []
        for _ in range(60):
            rects += scene.tick()
        self.assertTrue(rects)
        for p in scene.pulses:
            bx, by, bw, bh = scene.pulse_box(p)
            self.assertTrue(any(x <= bx + 1 and y <= by + 1 and x + w >= bx + bw - 1 and y + h >= by + bh - 1
                                for x, y, w, h in rects))


if __name__ == '__main__':
    unittest.main()


class TestLunetaPanel(unittest.TestCase):
    def test_nodes_line_clears_analysis_bar_and_footer(self):
        """Two games + analysis in a 210 px panel: the nodes line sits below the bar's glow."""
        from piwnica_dashboard.draw import Dashboard
        dash = object.__new__(Dashboard)
        texts, bars = [], []
        dash.panel = lambda cr, rect, title: None
        dash.row_bar = lambda *a, **k: None
        dash.fit = lambda cr, s, size, w, bold=False: s
        dash.text = lambda cr, x, y, s, size, color, bold=False, align='left': texts.append((y, size, s))
        dash.bar = lambda cr, x, y, w, h, pct, color: bars.append((y, h))
        game = {'name': 'G', 'daily_in': 3600, 'done': 1, 'tasks': 2, 'critical_left': 0}
        d = {'luneta': {'games': [game, dict(game)], 'agent_running': True, 'heartbeat': None, 'remote': True,
                        'analysis': {'of': 216, 'done': 123, 'nodes': ['felix-pc']}}}
        rect = (20, 830, 320, 210)
        dash.draw_luneta(None, rect, d)
        (bar_y, bar_h), = bars
        nodes_y, nodes_size, _ = next(t for t in texts if t[2].startswith('węzły'))
        footer_y, footer_size, _ = texts[-1]
        cap, desc = 0.75, 0.25                                              # JetBrains Mono proportions
        self.assertGreaterEqual(nodes_y - cap * nodes_size, bar_y + bar_h + 2 + 2)  # 2 px below the glow
        self.assertLessEqual(nodes_y + desc * nodes_size + 2, footer_y - cap * footer_size)  # above the footer


class TestLimitsPanelHeight(unittest.TestCase):
    def test_a_middle_height_before_the_lowest(self):
        rects = layout(np.zeros((1080, 1920), bool), ('pacman', 'updates', 'proxmox', 'claude', 'nfs', 'luneta'))
        self.assertEqual(rects['claude'][3], 185)  # 300 does not fit there, 110 would hide most rows


class TestNowPanel(unittest.TestCase):
    def draw(self, now, h=200):
        """(texts, rows) the "co teraz" panel puts down for this /api/companion/now."""
        from piwnica_dashboard.draw import Dashboard
        dash = object.__new__(Dashboard)
        texts, rows = [], []
        dash.panel = lambda cr, rect, title: None
        dash.fit = lambda cr, s, size, w, bold=False: s
        dash.text = lambda cr, x, y, s, size, color, bold=False, align='left': texts.append(s)
        dash.row_bar = lambda cr, x, y, w, label, pct, value, color=None, lw=None: rows.append((y, label, pct, value))
        dash.draw_now(None, (0, 0, 440, h), {'now': now})
        return texts, rows

    BASE = {'now': [], 'fixedSoon': [], 'chaos': {'score': 10, 'level': 'calm'}, 'majster': {'level': 4, 'percent': 37}}

    def test_day_bar_is_cut_at_100_but_the_number_is_full(self):
        _, rows = self.draw(dict(self.BASE, dayBar={'pct': 163, 'reservePct': 120, 'points': 49, 'target': 30}))
        (y, label, pct, value), = [r for r in rows if r[1] == 'dzień']
        self.assertEqual((pct, value), (100, '163% · zapas 1,2 d'))
        ys = sorted(r[0] for r in rows)
        self.assertTrue(all(b - a >= 16 for a, b in zip(ys, ys[1:])), ys)  # between chaos and majster, not on them
        self.assertNotIn('zaleg', ' '.join([label, value]).lower())

    def test_no_day_bar_leaves_the_panel_as_it_was(self):
        plain = self.draw(dict(self.BASE))
        self.assertEqual(self.draw(dict(self.BASE, dayBar=None)), plain)
        self.assertEqual(self.draw(dict(self.BASE, dayBar={})), plain)
        self.assertEqual([r[1] for r in plain[1]], ['chaos', 'majster 4'])

    def test_a_low_pinned_panel_skips_the_row(self):
        _, rows = self.draw(dict(self.BASE, dayBar={'pct': 40, 'reservePct': 0}), h=180)
        self.assertNotIn('dzień', [r[1] for r in rows])


class TestFormat(unittest.TestCase):
    def test_reset_shown_as_local_date_and_time(self):
        from datetime import datetime
        from piwnica_dashboard.draw import fmt_at
        self.assertEqual(fmt_at(datetime(2026, 10, 26, 14, 5).timestamp()), '26.10 14:05')

    def test_countdown_in_hours_and_minutes(self):
        from piwnica_dashboard.draw import fmt_left
        self.assertEqual(fmt_left(42 * 60), '42min')
        self.assertEqual(fmt_left(6600), '1h 50min')
        self.assertEqual(fmt_left(86400 + 17 * 3600), '1d 17h')
