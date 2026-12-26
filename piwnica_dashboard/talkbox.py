"""`piwnica-dashboard talk`: a one-line box to write to the character in, under the place of her speech
bubble. Enter hands the sentence to the running dashboard (talk.request_say) and closes the box; Esc or a
click elsewhere closes it without a word.

Its own small process, started from a keyboard shortcut or by the bubble's "Odpowiedz": the dashboard's
windows stay click-through and never take the keyboard.
"""
import gi

gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import config as config_mod  # noqa: E402
from . import talk  # noqa: E402

HINT = 'Napisz do niej…  Enter wysyła, Esc zamyka'
HEIGHT = 44
# the dashboard's panel look, like the bubble in mascot.html
CSS = b"""
window { background-color: rgba(24, 24, 24, 0.94); border: 1px solid #00ff66; border-radius: 10px; }
entry { background: transparent; border: none; box-shadow: none; outline: none; color: #d7fce1;
  caret-color: #00ff66; font-family: 'JetBrains Mono', monospace; font-size: 15px; padding: 0 14px; min-height: 42px; }
entry selection { background-color: #1a4d1a; color: #d7fce1; }
.hint { color: #4f7d5b; font-family: 'JetBrains Mono', monospace; font-size: 15px; margin-left: 15px; }
"""


def _num(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def box(mon, mascot_sec=None, place=None, bubble=None):
    """(x, y, width) of the box on the screen. With the character on: [mascot] talk_box = [x, y, width] in
    her window, or "auto" = as wide as her bubble and under her chin, so the bubble (at the top of her
    window) and her face stay in sight. Without her, the middle of the monitor.
    `place` / `bubble` = mascot.place / mascot.bubble_box (left out: no character).

    "Under her chin" is worked out like mascot.html places the model: it stands on the bottom edge, as tall
    as the window times `zoom`, its eyes at `eyes` of its height (a model narrower than its window; for a
    wide one set talk_box by hand)."""
    sec = mascot_sec or {}
    if not sec.get('enabled') or place is None or bubble is None:
        w = min(560, mon['w'] - 16)
        return mon['x'] + (mon['w'] - w) // 2, mon['y'] + mon['h'] // 2 - HEIGHT // 2, w
    x, y, w, h = place(sec, mon['w'], mon['h'])
    fixed = sec.get('talk_box', 'auto')
    if isinstance(fixed, (list, tuple)) and len(fixed) == 3 and all(isinstance(v, (int, float)) for v in fixed):
        bx, by, bw = int(fixed[0]), int(fixed[1]), max(200, int(fixed[2]))
    else:
        b = bubble(sec)
        bw = min(b['w'], w - 16)
        bx = (w - bw) // 2 if b['x'] is None else b['x']
        zoom, eyes = min(3.0, max(0.1, _num(sec.get('zoom'), 1.0))), min(0.8, max(0.0, _num(sec.get('eyes'), 0.2)))
        by = int(h * (1 - zoom * (0.895 - eyes)))  # eyes + a tenth of the model's height: below the chin
    return mon['x'] + x + max(0, min(bx, w - bw)), mon['y'] + y + max(0, min(by, h - HEIGHT)), min(bw, w)


class TalkBox(Gtk.Window):
    def __init__(self, x, y, w, send):
        super().__init__(type=Gtk.WindowType.TOPLEVEL, title='piwnica-dashboard-talk')
        self.send, self.sent = send, False
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)
        style = Gtk.CssProvider()
        style.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(screen, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_resizable(False)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.set_default_size(w, HEIGHT)
        self.move(x, y)
        self.entry = Gtk.Entry()
        self.entry.set_max_length(talk.SAID_MAX)
        self.entry.connect('activate', self.on_enter)
        # the hint is a label over the entry: GTK 3 hides an entry's own placeholder while it has the
        # keyboard, which this one always has
        self.hint = Gtk.Label(label=HINT, halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        self.hint.get_style_context().add_class('hint')
        self.entry.connect('changed', lambda e: self.hint.set_visible(not e.get_text()))
        self.entry.connect('preedit-changed', lambda e, pre: self.hint.set_visible(not (pre or e.get_text())))
        over = Gtk.Overlay()
        over.add(self.entry)
        over.add_overlay(self.hint)
        over.set_overlay_pass_through(self.hint, True)
        self.add(over)
        self.connect('key-press-event', self.on_key)
        self.connect('destroy', Gtk.main_quit)
        self.show_all()
        self.move(x, y)  # again once mapped: some window managers place a new window themselves
        GLib.idle_add(self.take_focus)
        # a click elsewhere closes it -- armed a moment later: the focus may come and go while the window maps
        GLib.timeout_add(400, lambda: self.connect('focus-out-event', lambda *_: self.close() or False) and False)

    def take_focus(self):
        """A window that no key press or click opened gets no focus from a careful window manager:
        ask for it with the X server's own time."""
        try:
            gi.require_version('GdkX11', '3.0')
            from gi.repository import GdkX11
            self.present_with_time(GdkX11.x11_get_server_time(self.get_window()))
        except (ImportError, ValueError, TypeError):  # not X11
            self.present()
        self.entry.grab_focus()
        return False

    def on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def on_enter(self, entry):
        text = entry.get_text().strip()
        if text and not self.sent:
            self.sent = True
            self.send(text)
        self.close()


def run(cfg, send=talk.request_say):
    """Opens the box where the configuration puts the character and waits for Enter or Esc. 0 = sent."""
    from . import mascot
    from .app import monitors
    mons = monitors()
    i = config_mod.pick_monitor(mons, cfg['display'].get('monitor', 'auto'))
    if i is None:
        print('piwnica-dashboard: no monitor found')
        return 1
    GLib.set_prgname('piwnica-dashboard-talk')  # the window's class for the window manager, not "__main__.py"
    Gdk.set_program_class('Piwnica-dashboard-talk')
    win = TalkBox(*box(mons[i], cfg.get('mascot'), mascot.place, mascot.bubble_box), send)
    if (cfg.get('wise_one') or {}).get('voice'):
        talk.request_wake()
    Gtk.main()
    return 0 if win.sent else 1
