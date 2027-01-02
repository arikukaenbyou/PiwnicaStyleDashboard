"""GTK side: one transparent window per monitor in the "below" layer (above the wallpaper
and desktop icons, under every normal window), click-through, switched off while a game runs
(see games.py) or a fullscreen window (a video) has focus.

Click-through detail that matters: the empty input shape is set on the *widget*
(GTK keeps it and re-applies it on map/size-allocate) and re-applied after every show.
Setting it once on the GdkWindow at "realize" gets reset by GTK after a hide/show, and a
full-screen window then swallows every click on the desktop.
"""
import fcntl
import os
import signal
import subprocess
import sys
import time

import cairo
import gi

gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import __version__, games, health  # noqa: E402
from . import config as config_mod  # noqa: E402
from .anvil import AnvilWatch  # noqa: E402
from .collect.t3code import app_link  # noqa: E402
from .collector import Collector  # noqa: E402
from .context import active_prop, idle_seconds  # noqa: E402
from .games import game_running  # noqa: E402
from .hotkey import pretty  # noqa: E402
from .media import MediaWatcher  # noqa: E402
from .scene import Scene, load_holdout  # noqa: E402

TITLE = 'piwnica-dashboard'
AWAY = 120  # s without the mouse and the keyboard: nobody is there to hear a question


def monitors():
    """[{'name', 'w', 'h', 'x', 'y', 'primary'}] from GDK (connector names like xrandr)."""
    disp, screen = Gdk.Display.get_default(), Gdk.Screen.get_default()
    out = []
    for i in range(disp.get_n_monitors()):
        m = disp.get_monitor(i)
        g = m.get_geometry()
        out.append({'name': screen.get_monitor_plug_name(i) or f'monitor{i}', 'w': g.width, 'h': g.height,
                    'x': g.x, 'y': g.y, 'primary': m.is_primary()})
    return out


def steady(fn, what):
    """fn as a timer callback that outlives an exception: GLib drops a timer whose callback raises, so one
    bad answer or a full disk would end it until the next restart. The same trouble is logged once."""
    last = None

    def run():
        nonlocal last
        err = None
        try:
            fn()
        except Exception as e:  # noqa: BLE001 -- logged, tried again at the next tick
            err = f'{type(e).__name__}: {e}'[:160]
            if err != last:
                print(f'{TITLE}: {what} failed: {err}', flush=True)
        last = err
        return True
    return run


def is_fullscreen_focused():
    return '_NET_WM_STATE_FULLSCREEN' in active_prop('_NET_WM_STATE')


class Board(Gtk.Window):
    def __init__(self, mon, scene):
        super().__init__(type=Gtk.WindowType.TOPLEVEL, title=TITLE)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is None or not screen.is_composited():
            raise SystemExit('piwnica-dashboard: needs a compositing window manager '
                             '(XFCE: Window Manager Tweaks > Compositor; otherwise e.g. picom)')
        self.set_visual(visual)
        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_keep_below(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.stick()
        self.move(mon['x'], mon['y'])
        self.set_default_size(mon['w'], mon['h'])
        self.scene = scene
        self.input_shape_combine_region(cairo.Region())
        for sig in ('realize', 'map-event', 'size-allocate'):
            self.connect(sig, self.click_through)
        # frames are rendered here, in a client-side image, and only the changed rectangles go to
        # the window: drawn straight on the window, the gradients and strokes are rasterised
        # by the X server itself, which cost Xorg ~3x more CPU than the whole dashboard
        self.back = cairo.ImageSurface(cairo.FORMAT_ARGB32, mon['w'], mon['h'])
        self.connect('draw', self.on_draw)
        self.show_all()
        self.click_through()

    def on_draw(self, _w, cr):
        rects = cr.copy_clip_rectangle_list()
        bcr = cairo.Context(self.back)
        for r in rects:
            bcr.rectangle(r.x, r.y, r.width, r.height)
        bcr.clip()
        self.scene.draw(bcr)
        self.back.flush()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_surface(self.back, 0, 0)
        cr.paint()
        return False

    def click_through(self, *_):
        self.input_shape_combine_region(cairo.Region())
        win = self.get_window()
        if win is not None:
            win.input_shape_combine_region(cairo.Region(), 0, 0)
        return False

    def invalidate(self, rects):
        for x, y, w, h in rects:
            self.queue_draw_area(x, y, w, h)


class App:
    def __init__(self, cfg):
        disp = cfg['display']
        mons = monitors()
        dash_i = config_mod.pick_monitor(mons, disp.get('monitor', 'auto'))
        self.boards = []
        for i, m in enumerate(mons):
            if i != dash_i and not disp.get('traces_on_other_monitors', True):
                continue
            hold_path = config_mod.resolve_holdout(cfg['holdout'].get('path', 'auto'), m['name'], m['w'], m['h'])
            holdout = load_holdout(hold_path, m['w'], m['h'])
            collector = Collector(cfg) if i == dash_i else None
            scene = Scene(m['w'], m['h'], seed=1000 + i, tint=float(disp.get('tint', 0.45)), holdout=holdout, collector=collector,
                          bar_fx=bool(disp.get('bar_fx', True)), panels=disp.get('panels'),
                          fixed=config_mod.fixed_layout(cfg, m['w'], m['h']))
            role = 'dashboard' if collector else 'traces'
            print(f'{TITLE}: {m["name"]} {m["w"]}x{m["h"]} {role}, holdout: {hold_path or "none"}'
                  + (f', panels: {scene.dash.rects}' if scene.dash else ''), flush=True)
            self.boards.append(Board(m, scene))
        self.mascot = start_mascot(cfg, mons[dash_i]) if dash_i is not None else None
        if self.mascot is not None and (cfg.get('mascot') or {}).get('under_panels'):
            for b in self.boards:
                if b.scene.dash is not None:
                    self.mascot.set_cutouts(b.scene.dash.rects.values())
        self.paused = self.playing = False
        ask = cfg.get('wise_one') or {}
        # looked for only where the answer matters: every round asks the X server and the players
        self.media = MediaWatcher()
        if ask.get('enabled') and self.mascot is not None:
            self.media.start()
        self.wise = WiseOneDriver.start(cfg, self.mascot, self.claude_limits, lambda: self.paused, lambda: self.playing,
                                        self.panel_data, watching=lambda: self.media.active)
        watch = AnvilWatch.from_config(cfg, self.strike, log=lambda s: print(s, flush=True))
        if watch is not None:
            GLib.timeout_add_seconds(2, steady(watch.tick, 'anvil'))
        self.dashboard_in_games = bool(disp.get('dashboard_in_games', True))
        self.mascot_in_games = bool((cfg.get('mascot') or {}).get('in_games', False))
        fps = max(5, min(60, int(disp.get('fps', 30))))
        GLib.timeout_add(1000 // fps, self.tick)
        GLib.timeout_add(1000, self.dash_tick)
        GLib.timeout_add(1500, self.check_fullscreen)
        # heartbeat for Luneta's monitor (health.py): written from this loop, so a hang shows as a stale file
        self.started = time.time()
        self.health_path = health.default_path()
        self.write_health()
        GLib.timeout_add_seconds(health.INTERVAL, self.write_health)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self.cycle)
        for s in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, s, self.quit)

    def live(self):
        return [b for b in self.boards if not self.paused or (b.scene.dash is not None and self.dashboard_in_games)]

    def tick(self):
        for b in self.live():
            b.invalidate(b.scene.tick())
        return True

    def strike(self):
        """The anvil on the dashboard monitor; False when it is not on screen right now."""
        return any([b.scene.strike() for b in self.live() if b.scene.dash is not None])

    def dash_tick(self):
        for b in self.live():
            try:
                b.invalidate(b.scene.dash_tick())
            except Exception as e:  # noqa: BLE001 -- one bad sample must not stop the refresh
                print(f'{TITLE}: sample failed: {e}', flush=True)
        return True

    def check_fullscreen(self):
        """A game or a fullscreen window switches the traces off; the dashboard monitor keeps
        running (display.dashboard_in_games) -- it is there to watch the game's load."""
        playing = game_running()
        if playing and not self.playing:  # a wrong guess here silences her and hides the traces: the log says what it was
            print(f'{TITLE}: game mode on: {(games.running() or ("", None))[0] or "a process without a name"}', flush=True)
        self.playing = playing
        fs = self.playing or is_fullscreen_focused()
        if fs == self.paused:
            return True
        self.paused = fs
        if self.mascot is not None and not self.mascot_in_games:  # off for the whole game unless [mascot] in_games
            self.mascot.pause(fs)
        for b in self.boards:
            if b.scene.dash is not None and self.dashboard_in_games:
                continue
            if fs:
                b.hide()
            else:
                b.show_all()
                b.click_through()
        return True

    def panel_data(self):
        """What the panels show right now (the collector's last sample), for Wise One's answers."""
        dash = next((b.scene.dash for b in self.boards if b.scene.dash is not None), None)
        return (dash.c.data if dash is not None else None) or {}

    def claude_limits(self):
        """The Claude limits the dashboard already polls (its claude panel), for Wise One's limit check."""
        cl = self.panel_data().get('claude') or {}
        return cl.get('limits') if isinstance(cl, dict) else None

    def cycle(self):
        """SIGUSR1: hide/show every window -- used by the click-through check."""
        for b in self.boards:
            b.hide()
            b.show_all()
            b.click_through()
        return True

    def write_health(self):
        dash = next((b.scene.dash for b in self.boards if b.scene.dash is not None), None)
        data = dash.c.data if dash is not None else None
        doc = health.snapshot(time.time(), self.started, __version__, self.paused, health.mascot_state(self.mascot),
                              data or {}, wise_one=self.wise.status() if self.wise else None)
        try:
            health.write(self.health_path, doc)
        except OSError as e:
            print(f'{TITLE}: health file: {e}', flush=True)
        return True

    def quit(self):
        health.remove(self.health_path)
        self.media.close()
        if self.wise:
            self.wise.close()
        Gtk.main_quit()
        return False


class WiseOneDriver:
    """[wise_one]: Wise One asks in the character's speech bubble (wise_one.py decides what, the
    collectors poll T3 Code and Vikunja in their own threads) and answers what the owner writes to
    her (talk.py). Needs the character on screen."""

    @classmethod
    def start(cls, cfg, mascot, limits, game=lambda: False, playing=lambda: False, panels=lambda: None,
              watching=lambda: False):
        sec = dict(cfg.get('wise_one') or {})
        if not sec.get('enabled'):
            return None
        if mascot is None:
            print(f'{TITLE}: wise one off, it needs the [mascot] character', flush=True)
            return None
        bu = cfg.get('builds') or {}
        if not sec.get('forgejo_url') and bu.get('forgejo_url'):
            sec['forgejo_url'] = bu['forgejo_url']
        if not sec.get('forgejo_token_file') and bu.get('token_file'):
            sec['forgejo_token_file'] = bu['token_file']
        return cls(sec, mascot, limits, game, playing, panels, cfg.get('_path'), watching=watching)

    def __init__(self, sec, mascot, limits, game=lambda: False, playing=lambda: False, panels=lambda: None,
                 config_path=None, watching=lambda: False):
        # game(): a game or anything fullscreen, the questions may have to wait; playing(): really a game;
        # watching(): video/anime in Jellyfin, Netflix, fullscreen browser or a local video player
        from . import wise_one
        from .collect.t3code import T3Collector
        from .collect.vikunja import VikunjaCollector
        self.mod, self.mascot, self.limits, self.game, self.playing = wise_one, mascot, limits, game, playing
        self.watching = watching
        self.panels = panels
        self.ask_in_games = bool(sec.get('in_games', False))
        self.ask_in_media = bool(sec.get('in_media', False))
        self.config_path = config_path
        log = lambda s: print(s, flush=True)  # noqa: E731
        self.wise = wise_one.WiseOne(sec, log=log, config_path=config_path)
        self.talk, self.moods, self.reacted, self.linked = None, sec.get('moods') or {}, None, False
        self.voice, self.voice_on, self.said_aloud, self.in_game, self.in_media = None, bool(sec.get('voice')), None, False, False
        self.phone = self.stt = self.mic = self.mic_error = None
        self.voice_asks, self.asked_aloud = sec.get('voice_asks', True), {}
        if sec.get('talk', True):
            from . import talk
            from .voice import Voice
            self.talk = talk
            talker = talk.Talker.for_wise(sec, self.wise, panels, log=log, config_path=config_path)
            self.wise.talker, self.linked = talker.answer, talker.link is not None
            self.wise.on_change = lambda: GLib.idle_add(self.refresh)  # from the answering thread: show it now
            self.voice = Voice.from_config(sec, self.may_speak, log=log)
            from .mic import Mic
            from .phone import Phone
            from .stt import Transcriber
            self.stt = Transcriber(sec, log=log)  # one model for the microphone and the phone
            self.mic_on = bool(sec.get('mic'))
            self.mic = Mic(sec, self.stt, on_text=lambda text: GLib.idle_add(self.take_in, [text]),
                           on_start=lambda: GLib.idle_add(self.listen), on_change=lambda: GLib.idle_add(self.refresh), log=log)
            self.phone = Phone.from_config(sec, self.wise, panels, talker, log=log, config_path=config_path,
                                           transcriber=self.stt)
            if self.phone:
                self.phone.start()
            self.wise.recover()  # an action the last run was cut short in
            GLib.timeout_add(400, steady(self.hear, 'wise one talk'))
        self.t3 = T3Collector(sec.get('t3_home', '~/.t3'), interval=int(sec.get('t3_interval', 30)))
        self.vik = (VikunjaCollector(sec['vikunja_url'], sec.get('token_file', ''), repos_dir=sec.get('repos_dir', '~/Projects'),
                                     repos=sec.get('repos') or {}, due_days=sec.get('due_days', 2),
                                     overdue_max_days=sec.get('overdue_max_days', 30), candidates=sec.get('candidates', 5),
                                     interval=int(sec.get('vikunja_interval', 300)), skip_repos=sec.get('skip_repos') or ())
                    if sec.get('vikunja_url') else None)
        self.away = False
        mascot.on_answer = self.on_answer
        print(f'{TITLE}: wise one on: T3 Code' + (', Vikunja' if self.vik else ' (no vikunja_url)')
              + (', talk' if self.talk else '') + (', memory link' if self.linked else '')
              + (', voice' if self.voice else '') + (', phone' if self.phone else '')
              + (f', microphone ({pretty(self.mic.key)})' if self.mic and self.mic_on and self.stt.available() else ''), flush=True)
        GLib.timeout_add_seconds(2, steady(self.tick, 'wise one'))

    def hear(self):
        """What the owner wrote to her since the last look (`piwnica-dashboard talk`): one directory
        listing. Taken also while she is hidden: the answer waits in the bubble until she is back."""
        said = self.talk.take_said()
        if self.voice and self.talk.take_wake():
            self.voice.wake()  # the box is open: it loads while the owner writes and she thinks
        if said:
            self.take_in(said)

    def take_in(self, said):
        """Sentences of the owner's, typed or spoken: in the bubble now, the answer follows."""
        for text in said:
            self.wise.said(text)
        if self.voice:
            self.voice.wake()
        self.tick()
        return False

    def listen(self):
        """The owner holds the key and speaks: she is quiet meanwhile, and her voice may start loading."""
        if self.voice:
            self.voice.wake()
        return False

    def mic_may_listen(self):
        """[wise_one] mic as it is in the file now. Never under a game (the recognition takes half the processor) and not
        while she is hidden: then nothing on the screen would say that the microphone is open."""
        if self.playing() or self.mascot.paused or not self.mascot.ready:
            return False
        on = config_mod.read_value(self.config_path, 'wise_one', 'mic', False) if self.config_path else self.mic_on
        why = ('speech recognition is off or not set up (stt, stt_python, stt_models_dir)'
               if on and not self.stt.available() else None)
        if why and why != self.mic_error:
            print(f'{TITLE}: wise one: no microphone: {why}', flush=True)
        self.mic_error = why
        return bool(on) and not why

    def _media_quiet(self):
        return bool(getattr(self, 'watching', lambda: False)()) and not bool(getattr(self, 'ask_in_media', False))

    def may_speak(self):
        """[wise_one] voice as it is in the file now, so that switching it off works at once; never over a game,
        anything fullscreen, or while watching video/anime."""
        on = config_mod.read_value(self.config_path, 'wise_one', 'voice', False) if self.config_path else self.voice_on
        return bool(on) and not self.playing() and not self.game() and not self._media_quiet()

    def refresh(self):
        """Her answer has come (the answering thread asks for this through the main loop): no waiting for the tick."""
        steady(self.tick, 'wise one')()
        return False

    def show(self, q):
        """The question in the bubble, or none. An answer of hers also gets the face and the gesture of its
        mood, once."""
        m = self.mascot
        heard = self.mic.question() if self.mic else None
        if heard:  # over whatever stands there, which is back afterwards: a question, an answer on its way
            if heard.get('wait') and q and q['kind'] == 'talk' and not q.get('wait'):
                # her answer stays in sight, as it does over the box to write in; it may have come just now
                heard = dict(q, id=f'{heard["id"]} {q["id"]}', head=f'{heard["head"]}: {heard["text"]}', choices=[],
                             note=heard.get('note'))
            m.ask(heard)
            return
        if q is None:
            m.unask()
            return
        m.ask(q)
        if self.talk and q.get('mood') and q['id'] != self.reacted:
            self.reacted = q['id']
            m.react(self.talk.mood_acts(q['mood'], m.can['motions'], m.can['emotes'], self.moods))
        if self.voice and q.get('aloud') and q.get('aloud') != self.said_aloud:  # once, whatever else the bubble changes
            self.said_aloud = q['aloud']
            self.voice.say(q.get('say') or q['text'])
        elif self.voice and q['kind'] != 'talk':
            self.ask_aloud(q)

    @staticmethod
    def _voice_allows(asks, kind):
        """Whether [wise_one] voice_asks lets a question of `kind` be read aloud (bool or list of kinds)."""
        if isinstance(asks, bool):
            return asks
        if isinstance(asks, (list, tuple, set)):
            return bool(asks) and (kind in asks or kind == 'test')
        return bool(asks)

    def ask_aloud(self, q):
        """A question of hers, once -- also when it comes back in an hour -- and not into an empty room: it waits until
        the owner touches the mouse or the keyboard. A reminder is said when its time comes."""
        asks = (config_mod.read_value(self.config_path, 'wise_one', 'voice_asks', self.voice_asks)
                if self.config_path else self.voice_asks)
        if not self._voice_allows(asks, q['kind']) or self.asked_aloud.get(q['key']) == q['sig'] or not self.voice.allowed():
            return
        if q['kind'] not in ('remind', 'test') and (idle_seconds() or 0) > AWAY:
            return
        self.asked_aloud[q['key']] = q['sig']
        self.voice.say(q.get('say') or q['text'])

    def tick(self):
        m = self.mascot
        if self.playing() != self.in_game:
            self.in_game = not self.in_game
            if self.in_game:
                for part in (self.voice, self.stt):
                    if part:
                        part.release()
        if self.mic:
            self.mic.enable(self.mic_may_listen())
        watching_now = bool(getattr(self, 'watching', lambda: False)())
        media_quiet = watching_now and not bool(getattr(self, 'ask_in_media', False))
        if self.voice and media_quiet != getattr(self, 'in_media', False):
            self.in_media = media_quiet
            if media_quiet:
                self.voice.hush()
        hidden = m.paused or not m.ready  # for a game: the questions wait (and do not time out)
        quiet = hidden or media_quiet or (self.game() and not self.ask_in_games)  # she stays ([mascot] in_games), the questions wait
        if self.talk or not quiet:  # what the owner writes to her is answered at once, also during a game: she is
            panels = self.panels() if getattr(self, 'panels', None) else None
            self.wise.feed(t3=self.t3.sample(), vik=self.vik.sample() if self.vik else None,  # told what is true now
                           limits=self.limits(), game=self.playing(), watching=watching_now, panels=panels)
        if hidden:
            self.away = True
            return True
        test = self.mod.take_test(self.mod.ask_path())
        if test:
            self.wise.test(test)
        if quiet:  # only what the owner asked for himself shows (a test, a conversation)
            self.away = True
            self.show(self.wise.owner_question())
            return True
        if self.away:
            self.away = False
            self.wise.resume()
        self.show(self.wise.step())
        return True

    def on_answer(self, qid, choice):
        stays = False
        if self.voice:
            self.voice.hush()
        for kind, arg in self.wise.answer(qid, choice):
            if kind == 'open' and arg:
                link = app_link(arg, Gio.AppInfo.get_default_for_uri_scheme)
                self.spawn(['xdg-open', link], f'cannot open {link}')
            elif kind == 'talk':  # "Odpowiedz": her answer stays in sight, the box to write in opens under it
                stays = True
                self.spawn([sys.executable, '-m', 'piwnica_dashboard',
                            *(['--config', self.config_path] if self.config_path else []), 'talk'], 'cannot open the talk box')
        if not stays:
            self.mascot.unask()
        self.tick()  # a follow-up question (the other model, a time) shows at once

    @staticmethod
    def spawn(cmd, trouble):
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            print(f'{TITLE}: wise one: {trouble}: {e}', flush=True)

    def status(self):
        st = self.wise.status()
        if self.voice and self.voice.error:
            st['error'] = st['error'] or f'voice: {self.voice.error}'
        trouble = self.mic and (self.mic_error or self.mic.trouble())
        if trouble:
            st['error'] = st['error'] or f'mic: {trouble}'
        return st

    def close(self):
        if self.mic:
            self.mic.close()
        if self.phone:
            self.phone.close()
        if self.stt:
            self.stt.close()
        if self.voice:
            self.voice.close()


def start_mascot(cfg, mon):
    """The Live2D character ([mascot]) on the dashboard monitor, or None when it is off or
    something it needs is missing -- the dashboard runs on without it."""
    sec = cfg.get('mascot') or {}
    if not sec.get('enabled'):
        return None
    from . import mascot
    if mascot.WebKit2 is None:
        print(f'{TITLE}: mascot off, webkit2gtk-4.1 is not installed', flush=True)
        return None
    paths, missing = mascot.files(sec)
    if missing:
        print(f'{TITLE}: mascot off, [mascot] files missing: {", ".join(missing)}', flush=True)
        return None
    print(f'{TITLE}: mascot on {mon["name"]} at {mascot.place(sec, mon["w"], mon["h"])}', flush=True)
    return mascot.Mascot(mon, sec, paths, log=lambda s: print(s, flush=True))


def single_instance():
    """Lock held for the life of the process: a second copy would stack its layer on the first
    one (the wallpaper tint and the panel backgrounds applied twice)."""
    path = os.path.join(os.environ.get('XDG_RUNTIME_DIR') or '/tmp', f'piwnica-dashboard-{os.getuid()}.lock')
    f = open(path, 'a+')  # noqa: SIM115 -- kept open on purpose
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit('piwnica-dashboard: already running (pkill -f "piwnica_dashboard run" to restart)')
    return f


def run(cfg):
    lock = single_instance()  # noqa: F841 -- released when the process exits
    App(cfg)
    Gtk.main()
