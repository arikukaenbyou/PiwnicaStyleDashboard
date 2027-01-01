"""Is the owner watching a video or anime right now? Then Wise One stays quiet: no questions in the
bubble and no voice, even while [wise_one] in_games = true.

Three checks, all local (nothing of a window title or MPRIS track is ever stored, logged or sent to a
model -- this module only answers True or False):
1. A dedicated local video player is running in /proc (mpv, vlc, jellyfin-media-player, celluloid, ...).
   One that says over MPRIS what it does is believed: paused or stopped is not watching.
2. A session D-Bus MPRIS player is currently Playing: any video player, or a browser whose title/URL
   names a streaming site / episode (Jellyfin, Netflix, S4:E11, Odcinek 11, ...) or whose media is
   video-length (>= 10 min) with no music artist.
3. A visible (non-minimized) X11 window of a video player, or of a browser that is either fullscreen
   on any monitor (even without focus) or whose title names a streaming site / episode while that
   browser is Playing (an open Jellyfin tab on its own is not watching).

Fullscreen games are deliberately not matched here, so [wise_one] in_games keeps working for games.
"""
import os
import re
import subprocess
import threading

VIDEO_PLAYERS = {
    'mpv', 'vlc', 'celluloid', 'haruna', 'smplayer', 'totem', 'kodi', 'kodi.bin',
    'clapper', 'parole', 'dragon', 'mplayer', 'ffplay', 'showtime', 'stremio',
    'jellyfinmediaplayer', 'jellyfin-media-player', 'jellyfin-desktop',
    'plex', 'plexmediaplayer', 'plex-desktop', 'freetube', 'hypnotix',
}
VIDEO_WINDOW_CLASSES = {
    'mpv', 'vlc', 'celluloid', 'haruna', 'smplayer', 'totem', 'kodi', 'clapper',
    'parole', 'dragon', 'mplayer', 'showtime', 'stremio', 'freetube', 'hypnotix',
    'jellyfinmediaplayer', 'jellyfin media player', 'jellyfin-media-player', 'jellyfin-desktop',
    'plex', 'plexmediaplayer', 'plex-desktop',
}
BROWSERS = {
    'chromium', 'chromium-browser', 'google-chrome', 'chrome', 'firefox', 'firefox-esr',
    'brave', 'brave-browser', 'vivaldi', 'vivaldi-stable', 'opera', 'microsoft-edge',
    'zen', 'zen-browser', 'librewolf', 'waterfox', 'floorp', 'epiphany',
}
# Streaming services and episode markers (Jellyfin web player uses "<Title> - S4:E11 - Odcinek 11").
MEDIA_RE = re.compile(
    r'jellyfin|netflix|crunchyroll|disney\+|prime\s+video|hbo\s+max|shinden|docchi|'
    r'wbijam|ogl[aą]daj\s*anime|anime-odcinki|aniwatch|hianime|9anime|gogoanime|'
    r'stremio|cda\.pl|'
    r'\bs\d{1,2}\s*[:xX.\-]?\s*e\d{1,3}\b|'
    r'\b(?:odcinek|episode|ep\.?)\s*\d+\b',
    re.IGNORECASE,
)
LONG_VIDEO_US = 600_000_000  # 10 min in MPRIS microseconds: episodes (~24 min) and movies, not songs


def player_running(proc='/proc', idle=()):
    """True when a dedicated local video player is running, other than those in `idle` (see idle_players)."""
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return False
    for pid in pids:
        try:
            with open(f'{proc}/{pid}/cmdline', 'rb') as f:
                cmd = f.read()
        except OSError:
            continue
        if not cmd:
            continue
        exe = cmd.split(b'\0', 1)[0].rsplit(b'/', 1)[-1].decode(errors='ignore').lower()
        if exe in VIDEO_PLAYERS and exe not in idle:
            return True
    return False


def _mpris_tail(bus_name):
    return bus_name.removeprefix('org.mpris.MediaPlayer2.').split('.')[0].lower()


def _mpris_kind(bus_name):
    """'video', 'browser', or None for an org.mpris.MediaPlayer2.<tail> bus name."""
    tail = _mpris_tail(bus_name)
    if tail in VIDEO_PLAYERS or tail in VIDEO_WINDOW_CLASSES or 'jellyfin' in tail:
        return 'video'
    if tail in BROWSERS:
        return 'browser'
    return None


def _has_artist(meta):
    artist = meta.get('xesam:artist')
    if isinstance(artist, str):
        return bool(artist.strip())
    if isinstance(artist, (list, tuple)):
        return any(isinstance(a, str) and a.strip() for a in artist)
    return False


def is_mpris_media(bus_name, status, meta):
    """True when one MPRIS player snapshot represents active video/anime playback."""
    if status != 'Playing':
        return False
    kind = _mpris_kind(bus_name)
    if kind == 'video':
        return True
    if kind != 'browser':
        return False
    meta = meta if isinstance(meta, dict) else {}
    for key in ('xesam:title', 'xesam:url', 'xesam:album'):
        val = meta.get(key)
        if isinstance(val, str) and MEDIA_RE.search(val):
            return True
    length = meta.get('mpris:length')
    if isinstance(length, (int, float)) and not isinstance(length, bool) and length >= LONG_VIDEO_US and not _has_artist(meta):
        return True
    return False


def _gio_mpris_players():
    """[(bus_name, playback_status, metadata_dict)] via Gio session D-Bus (~3 ms), or []."""
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        return []
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        names = bus.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'ListNames', None, None, Gio.DBusCallFlags.NONE, 400, None,
        ).unpack()[0]
    except Exception:  # noqa: BLE001 -- no session bus (headless / SSH)
        return []
    out = []
    for name in names:
        if not name.startswith('org.mpris.MediaPlayer2.'):
            continue
        try:
            props = bus.call_sync(
                name, '/org/mpris/MediaPlayer2', 'org.freedesktop.DBus.Properties',
                'GetAll', GLib.Variant('(s)', ('org.mpris.MediaPlayer2.Player',)),
                None, Gio.DBusCallFlags.NONE, 400, None,
            ).unpack()[0]
        except Exception:  # noqa: BLE001
            continue
        out.append((name, props.get('PlaybackStatus'), props.get('Metadata') or {}))
    return out


def idle_players(items):
    """Names of the video players that are on the bus and none of whose instances plays."""
    tails = {_mpris_tail(bus) for bus, _, _ in items if _mpris_kind(bus) == 'video'}
    return tails - {_mpris_tail(bus) for bus, status, _ in items if status == 'Playing'}


def browser_playing(items):
    return any(status == 'Playing' and _mpris_kind(bus) == 'browser' for bus, status, _ in items)


def parse_xprop(text):
    """(classes_lower, states, title) from one `xprop -id <wid> WM_CLASS _NET_WM_STATE _NET_WM_NAME` output."""
    classes, states, title = [], set(), ''
    for line in (text or '').splitlines():
        if line.startswith('WM_CLASS'):
            classes = [c.strip().lower() for c in re.findall(r'"([^"]*)"', line) if c.strip()]
        elif line.startswith('_NET_WM_STATE'):
            states = set(re.findall(r'_NET_WM_STATE_[A-Z0-9_]+', line))
        elif line.startswith('_NET_WM_NAME') or (not title and line.startswith('WM_NAME')):
            m = re.search(r'=\s*"(.*)"\s*$', line)
            if m:
                title = m.group(1)
    return classes, states, title


def is_media_window(classes, states, title, playing=True, idle=()):
    """True for a visible (non-hidden) video player window, a fullscreen browser on any monitor, or a
    windowed browser showing Jellyfin / Netflix / an episode while a browser is `playing`."""
    if '_NET_WM_STATE_HIDDEN' in states:
        return False
    cls = set(classes)
    if cls & BROWSERS:  # first: an installed web app (Jellyfin, Netflix) is a browser window too
        if '_NET_WM_STATE_FULLSCREEN' in states:
            return True
        named = any('jellyfin' in c or 'netflix' in c for c in cls) or bool(title and MEDIA_RE.search(title))
        return playing and named
    players = {c for c in cls if c in VIDEO_WINDOW_CLASSES or 'jellyfin' in c}
    return bool(players) and not players & set(idle)


def _xprop(run, *args):
    try:
        return run(['xprop', *args], capture_output=True, text=True, timeout=1).stdout or ''
    except (OSError, subprocess.SubprocessError, ValueError):
        return ''


def window_watching(run=subprocess.run, playing=True, idle=(), classes=None):
    """True when any visible X11 window is a video player, a fullscreen browser, or a streaming/episode tab.
    `classes` ({window id: WM_CLASS}) is kept between calls: a window does not change its class, so only
    browsers and players are asked again, not every window on the desktop."""
    classes = {} if classes is None else classes
    wids = re.findall(r'0x[0-9a-f]+', _xprop(run, '-root', '_NET_CLIENT_LIST'))
    for gone in set(classes) - set(wids):
        del classes[gone]
    for wid in wids:
        known = classes.get(wid)
        if known is not None and not any(c in BROWSERS or c in VIDEO_WINDOW_CLASSES or 'jellyfin' in c for c in known):
            continue
        cls, states, title = parse_xprop(_xprop(run, '-id', wid, 'WM_CLASS', '_NET_WM_STATE', '_NET_WM_NAME', 'WM_NAME'))
        if cls:  # a window that has just opened may not have one yet
            classes[wid] = cls
        if is_media_window(cls, states, title, playing, idle):
            return True
    return False


def watching(proc='/proc', players=None, run=subprocess.run, classes=None):
    """True when the owner appears to be watching video/anime (local player, MPRIS or X11 window)."""
    items = (players or _gio_mpris_players)()
    if any(is_mpris_media(bus, status, meta) for bus, status, meta in items):
        return True
    idle = idle_players(items)
    return player_running(proc, idle) or window_watching(run, browser_playing(items), idle, classes)


class MediaWatcher:
    """Checks watching() in its own daemon thread so X11/D-Bus polling never stalls the GTK frame loop."""

    def __init__(self, check=None, interval=2.0):
        classes = {}
        self.check = check or (lambda: watching(classes=classes))
        self.interval = max(0.5, float(interval))
        self.active = False
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name='media-watch', daemon=True)
            self._thread.start()
        return self

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.active = bool(self.check())
            except Exception:  # noqa: BLE001 -- never kill the watcher
                pass
            self._stop.wait(self.interval)

    def close(self):
        self._stop.set()
