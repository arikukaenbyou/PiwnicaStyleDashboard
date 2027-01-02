import os
import tempfile
import unittest

from piwnica_dashboard.games import game_running, running


def fake_proc(*cmdlines):
    root = tempfile.mkdtemp()
    for i, args in enumerate(cmdlines, start=100):
        os.makedirs(f'{root}/{i}')
        with open(f'{root}/{i}/cmdline', 'wb') as f:
            f.write(b'\0'.join(a.encode() for a in args) + b'\0')
    os.makedirs(f'{root}/self')  # non-numeric entries are skipped
    return root


DESKTOP = [['/usr/lib/xorg/Xorg', ':0'], ['xfwm4'], ['/usr/bin/python3', 'ariku-flame-trail.py'],
           ['/home/u/.local/share/Steam/ubuntu12_64/steamwebhelper', '-lang=en'],
           ['/usr/bin/wineserver'], ['C:\\windows\\system32\\services.exe'], ['C:\\windows\\system32\\explorer.exe', '/desktop']]


class TestGames(unittest.TestCase):
    def test_plain_desktop_with_steam_client_and_idle_wine_is_not_a_game(self):
        self.assertFalse(game_running(fake_proc(*DESKTOP)))

    def test_steam_game(self):
        reaper = ['/home/u/.local/share/Steam/ubuntu12_32/reaper', 'SteamLaunch', 'AppId=438100', '--', 'proton', 'waitforexitandrun']
        self.assertTrue(game_running(fake_proc(*DESKTOP, reaper)))

    def test_native_linux_binary_named_exe_is_not_a_game(self):
        root = fake_proc(*DESKTOP, ['/home/u/.local/lib/node_modules/@opencode/cli/bin/opencode.exe', 'serve'])
        pid = str(100 + len(DESKTOP))
        os.symlink('/home/u/.local/lib/node_modules/@opencode/cli/bin/opencode.exe', f'{root}/{pid}/exe')
        self.assertFalse(game_running(root))
        os.remove(f'{root}/{pid}/exe')  # updated while it runs: still the same Linux program
        os.symlink('/home/u/.local/lib/node_modules/@opencode/cli/bin/opencode.exe (deleted)', f'{root}/{pid}/exe')
        self.assertFalse(game_running(root))
        self.assertIsNone(running(root))
        os.remove(f'{root}/{pid}/exe')  # the same .exe under Wine: the binary is the preloader
        os.symlink('/usr/lib/wine/x86_64-unix/wine64-preloader', f'{root}/{pid}/exe')
        self.assertTrue(game_running(root))

    def test_wine_game_from_heroic(self):
        self.assertTrue(game_running(fake_proc(*DESKTOP, ['Z:\\games\\SomeGame\\Game-Win64-Shipping.exe'])))

    def test_a_marker_inside_another_programs_argument_is_not_a_game(self):
        # earlyoom keeps games alive with an --avoid regex that names gamescope: no game for that
        earlyoom = ['/usr/bin/earlyoom', '-m', '5,3', '--avoid',
                    '^([^ ]*[.](exe|ex|e)|wineserver|reaper|steam|gamescope|SteamLaunch|lutris-wrapper)$']
        self.assertFalse(game_running(fake_proc(*DESKTOP, earlyoom)))

    def test_lutris_and_gamescope(self):
        self.assertTrue(game_running(fake_proc(*DESKTOP, ['/usr/bin/python3', '/usr/bin/lutris-wrapper', 'game'])))
        self.assertTrue(game_running(fake_proc(*DESKTOP, ['gamescope', '-f', '--', 'game'])))

    def test_battle_net_launcher_alone_is_not_a_game(self):
        bnet = [['lutris-wrapper: Battle.net' + ' ' * 40],
                ['c:\\windows\\system32\\umu.exe', '/games/World of Warcraft/World of Warcraft Launcher.exe'],
                ['\\\\?\\X:\\Steam\\files\\share\\wine/../xalia/xalia.exe'],
                ['C:/ProgramData/Battle.net/Agent/Agent.9852/Agent.exe', '--locale=enUS'],
                ['C:/Program Files (x86)/Battle.net/Battle.net.exe', '--game=wow_enus'],
                ['C:\\Program Files (x86)\\Battle.net\\Battle.net.exe', '--type=renderer']]
        self.assertFalse(game_running(fake_proc(*DESKTOP, *bnet)))
        # ...until the game itself starts
        self.assertTrue(game_running(fake_proc(*DESKTOP, *bnet, ['S:\\Games\\World of Warcraft\\_retail_\\Wow.exe'])))
        # a game run straight from Lutris still counts
        self.assertTrue(game_running(fake_proc(*DESKTOP, ['lutris-wrapper: Hades'])))

    def test_missing_proc(self):
        self.assertFalse(game_running('/nonexistent'))
        self.assertIsNone(running('/nonexistent'))

    def test_what_runs_and_since_when(self):
        reaper = ['/home/u/.local/share/Steam/ubuntu12_32/reaper', 'SteamLaunch', 'AppId=1', '--',
                  '/g/steamapps/common/SteamLinuxRuntime_sniper/_v2-entry-point', '--',
                  '/g/steamapps/common/Proton 10.0/proton', 'waitforexitandrun', '/g/steamapps/common/Przykład Gry/Gra.exe']
        for args, name in ((reaper, 'Przykład Gry'), (['lutris-wrapper: Hades'], 'Hades'), (['gamescope', '-f'], ''),
                           (['Z:\\games\\SomeGame\\Game-Win64-Shipping.exe'], 'Game-Win64-Shipping')):
            self.assertEqual(running(fake_proc(*DESKTOP, args)), (name, None), args)
        root = fake_proc(['gamescope', '-f'], reaper, ['Z:\\g\\launcher.exe'])
        with open(f'{root}/stat', 'w') as f:
            f.write('cpu 1 2\nbtime 1000000\n')
        for pid, secs in ((100, 50), (101, 60), (102, 90)):
            with open(f'{root}/{pid}/stat', 'w') as f:
                f.write(f'{pid} (a) b) S ' + '0 ' * 18 + f'{secs * os.sysconf("SC_CLK_TCK")} 0\n')
        self.assertEqual(running(root), ('Przykład Gry', 1000060))  # the one with a name, started first


if __name__ == '__main__':
    unittest.main()
