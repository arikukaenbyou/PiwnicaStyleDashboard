"""media.py: detecting anime/video playback in Jellyfin, Netflix, fullscreen browsers and local players.
Nothing of the host desktop is read here: /proc, MPRIS and xprop are fakes."""
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace

from piwnica_dashboard import media


def fake_proc(*cmdlines):
    root = tempfile.mkdtemp(prefix='piwnica-media-')
    for i, args in enumerate(cmdlines, start=100):
        os.makedirs(f'{root}/{i}')
        with open(f'{root}/{i}/cmdline', 'wb') as f:
            f.write(b'\0'.join(a.encode() for a in args) + b'\0')
    return root


class TestMediaPlayers(unittest.TestCase):
    def test_local_video_players_in_proc(self):
        d = fake_proc(['/usr/bin/python3', 'app.py'], ['/usr/lib/chromium/chromium'])
        self.addCleanup(shutil.rmtree, d, True)
        self.assertFalse(media.player_running(d))

        for cmd in (['/usr/bin/mpv', 'ep01.mkv'], ['/usr/bin/vlc', 'anime.mp4'],
                    ['/usr/bin/jellyfinmediaplayer'], ['/usr/bin/celluloid', 'x.mkv']):
            p = fake_proc(['/usr/bin/python3', 'app.py'], cmd)
            self.addCleanup(shutil.rmtree, p, True)
            self.assertTrue(media.player_running(p), cmd)

    def test_missing_proc_is_false(self):
        self.assertFalse(media.player_running('/nonexistent-proc-dir'))


class TestMpris(unittest.TestCase):
    def test_playing_video_player_or_anime_browser_matches(self):
        self.assertTrue(media.is_mpris_media('org.mpris.MediaPlayer2.mpv', 'Playing', {}))
        self.assertFalse(media.is_mpris_media('org.mpris.MediaPlayer2.mpv', 'Paused', {}))
        self.assertTrue(media.is_mpris_media(
            'org.mpris.MediaPlayer2.chromium.instance123', 'Playing',
            {'xesam:title': 'Odrodzony jako galareta - S4:E11 - Odcinek 11 (2026)', 'xesam:artist': [''], 'mpris:length': 1440450000},
        ))
        self.assertTrue(media.is_mpris_media(
            'org.mpris.MediaPlayer2.firefox.instance42', 'Playing',
            {'xesam:title': 'Netflix', 'xesam:artist': []},
        ))
        # Long HTML5 video without music artist (windowed Jellyfin/anime site without episode in title)
        self.assertTrue(media.is_mpris_media(
            'org.mpris.MediaPlayer2.chromium.instance1', 'Playing',
            {'xesam:title': 'Some Movie', 'xesam:artist': [''], 'mpris:length': 1500_000_000},
        ))

    def test_music_and_short_clips_do_not_false_positive(self):
        # Short song / YouTube track with channel artist
        self.assertFalse(media.is_mpris_media(
            'org.mpris.MediaPlayer2.chromium.instance1', 'Playing',
            {'xesam:title': 'Lo-fi beats', 'xesam:artist': ['Lofi Girl'], 'mpris:length': 3600_000_000},
        ))
        self.assertFalse(media.is_mpris_media(
            'org.mpris.MediaPlayer2.spotify', 'Playing',
            {'xesam:title': 'Track', 'xesam:artist': ['Band'], 'mpris:length': 200_000_000},
        ))
        self.assertFalse(media.is_mpris_media(
            'org.mpris.MediaPlayer2.chromium.instance1', 'Paused',
            {'xesam:title': 'Netflix', 'mpris:length': 1500_000_000},
        ))


class TestWindows(unittest.TestCase):
    def test_fullscreen_browser_unfocused_and_streaming_tabs_match(self):
        # Fullscreen Chromium on another monitor (no FOCUSED atom)
        out = ('WM_CLASS(STRING) = "chromium", "Chromium"\n'
               '_NET_WM_STATE(ATOM) = _NET_WM_STATE_MAXIMIZED_HORZ, _NET_WM_STATE_FULLSCREEN\n'
               '_NET_WM_NAME(UTF8_STRING) = "Some Anime - Chromium"\n')
        self.assertTrue(media.is_media_window(*media.parse_xprop(out)))

        # Windowed Jellyfin / Netflix / episode tab
        for title in ('Jellyfin - Chromium', 'Stranger Things - Netflix - Firefox',
                      'Odrodzony jako galareta - S4:E11 - Odcinek 11 (2026) - Chromium'):
            self.assertTrue(media.is_media_window(['chromium'], set(), title), title)

        # Windowed local player or Jellyfin PWA
        self.assertTrue(media.is_media_window(['gl', 'mpv'], set(), 'ep01.mkv - mpv'))
        self.assertTrue(media.is_media_window(['jellyfin.ariku.pl', 'chromium'], set(), 'Home'))

    def test_non_media_and_games_and_minimized_do_not_match(self):
        # Fullscreen game is NOT matched (so [wise_one] in_games still works for games)
        self.assertFalse(media.is_media_window(['wow.exe', 'steam_app_123'], {'_NET_WM_STATE_FULLSCREEN'}, 'World of Warcraft'))
        # T3 Code / terminal mentioning anime or Netflix in title is NOT a browser
        self.assertFalse(media.is_media_window(['com.t3tools.t3code'], {'_NET_WM_STATE_FOCUSED'},
                                               'nigdy nie gadaj jak oglądam anime (jellyfin/netflix)'))
        # Minimized browser with Netflix is ignored (active playback still caught via MPRIS)
        self.assertFalse(media.is_media_window(['chromium'], {'_NET_WM_STATE_HIDDEN'}, 'Netflix - Chromium'))
        # Normal browser tab
        self.assertFalse(media.is_media_window(['chromium'], {'_NET_WM_STATE_MAXIMIZED_VERT'}, 'GitHub - Chromium'))

    def test_window_watching_runs_xprop(self):
        props = {
            '0x1': 'WM_CLASS(STRING) = "com.t3tools.t3code"\n_NET_WM_STATE(ATOM) = _NET_WM_STATE_FOCUSED\n_NET_WM_NAME(UTF8_STRING) = "Netflix task"\n',
            '0x2': 'WM_CLASS(STRING) = "chromium", "Chromium"\n_NET_WM_STATE(ATOM) = _NET_WM_STATE_FULLSCREEN\n_NET_WM_NAME(UTF8_STRING) = "Episode 1 - Chromium"\n',
        }

        def fake_run(cmd, **kw):
            if '-root' in cmd:
                return SimpleNamespace(stdout='_NET_CLIENT_LIST(WINDOW): window id # 0x1, 0x2\n')
            return SimpleNamespace(stdout=props.get(cmd[2], ''))

        self.assertTrue(media.window_watching(run=fake_run))
        props['0x2'] = 'WM_CLASS(STRING) = "chromium", "Chromium"\n_NET_WM_STATE(ATOM) = \n_NET_WM_NAME(UTF8_STRING) = "Docs - Chromium"\n'
        self.assertFalse(media.window_watching(run=fake_run))

    def test_watching_combines_all_checks(self):
        d = fake_proc(['/usr/bin/python3'])
        self.addCleanup(shutil.rmtree, d, True)
        no_win = lambda cmd, **kw: SimpleNamespace(stdout='')  # noqa: E731
        self.assertFalse(media.watching(proc=d, players=lambda: [], run=no_win))
        self.assertTrue(media.watching(
            proc=d,
            players=lambda: [('org.mpris.MediaPlayer2.chromium.instance1', 'Playing', {'xesam:title': 'Netflix'})],
            run=no_win,
        ))


if __name__ == '__main__':
    unittest.main()
