"""Is a game running? Then the effects switch off -- also while it is windowed or alt-tabbed,
which the fullscreen check alone misses.

Looks for the launchers' own markers in /proc: Steam's `reaper SteamLaunch` (native and Proton
games), Lutris' `lutris-wrapper`, gamescope, and any Windows program under Wine/Proton
(Heroic, plain wine) that is not one of Wine's own background services. A game store left open
on its own (Battle.net in Lutris, often all day in the tray) is not a game: its game shows up as
its own .exe (Wow.exe) once it starts. A native Linux binary named *.exe (opencode) is not Wine.

running() also says what it took for a game and since when, for Wise One's answers and for the log.
"""
import os
import re

# whole arguments (or their file name), never any substring: earlyoom's --avoid regex names gamescope too
MARKERS = ('SteamLaunch', 'lutris-wrapper', 'gamescope')
WINE_SERVICES = {
    'wineserver', 'wineboot.exe', 'services.exe', 'explorer.exe', 'winedevice.exe', 'plugplay.exe',
    'svchost.exe', 'rpcss.exe', 'conhost.exe', 'start.exe', 'rundll32.exe', 'tabtip.exe',
    'steam.exe', 'steamwebhelper.exe', 'steamerrorreporter.exe',
    # Proton/umu helpers and the Battle.net launcher with its updater
    'umu.exe', 'xalia.exe', 'battle.net.exe', 'agent.exe', 'battle.net launcher.exe',
    'world of warcraft launcher.exe',
}
# Lutris renames its wrapper to "lutris-wrapper: <game name>"; these names are stores, not games
LUTRIS_LAUNCHERS = {'battle.net'}
# folders in steamapps/common that come along with a game and are none
STEAM_TOOLS = ('proton', 'steamlinuxruntime', 'steam linux runtime', 'steamworks shared')


def lutris_launcher(cmd):
    """True for the renamed wrapper of a store, e.g. b'lutris-wrapper: Battle.net   '."""
    head = cmd.split(b'\0', 1)[0].decode(errors='ignore')
    return head.startswith('lutris-wrapper:') and head.split(':', 1)[1].strip().lower() in LUTRIS_LAUNCHERS


def marked(cmd):
    """True when one of the arguments is a launcher marker: `SteamLaunch`, `.../gamescope`,
    `.../lutris-wrapper` or the renamed `lutris-wrapper: <game>`."""
    for arg in cmd.split(b'\0'):
        name = arg.decode(errors='ignore').rsplit('/', 1)[-1]
        if name in MARKERS or name.startswith('lutris-wrapper:'):
            return True
    return False


def _found(proc):
    """(pid, command line) of everything that counts as a game."""
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return
    for pid in pids:
        try:
            with open(f'{proc}/{pid}/cmdline', 'rb') as f:
                cmd = f.read()
        except OSError:
            continue
        if not cmd:
            continue
        if marked(cmd) and not lutris_launcher(cmd):
            yield pid, cmd
            continue
        exe = _exe(cmd).lower()
        if exe.endswith('.exe') and exe not in WINE_SERVICES and not native(f'{proc}/{pid}'):
            yield pid, cmd


def game_running(proc='/proc'):
    return next(_found(proc), None) is not None


def _exe(cmd):
    return cmd.split(b'\0', 1)[0].replace(b'\\', b'/').rsplit(b'/', 1)[-1].decode(errors='ignore').strip()


def name_of(cmd):
    """What a game's command line calls it: its folder in Steam's library, the name Lutris gave its wrapper, the
    .exe; '' when it says nothing (gamescope alone)."""
    text = cmd.replace(b'\0', b'\n').replace(b'\\', b'/').decode(errors='ignore')
    for folder in reversed(re.findall(r'steamapps/common/([^/\n]+)', text)):
        if not folder.lower().startswith(STEAM_TOOLS):
            return folder.strip()
    head = text.split('\n', 1)[0]
    if head.startswith('lutris-wrapper:'):
        return head.split(':', 1)[1].strip()
    exe = _exe(cmd)
    return exe[:-4] if exe.lower().endswith('.exe') else ''


def started(proc, pid):
    """When a process started, in epoch seconds; None when /proc does not say."""
    try:
        with open(f'{proc}/{pid}/stat', encoding='utf-8', errors='replace') as f:
            ticks = int(f.read().rsplit(')', 1)[1].split()[19])
        with open(f'{proc}/stat', encoding='utf-8') as f:
            boot = next(int(row.split()[1]) for row in f if row.startswith('btime '))
        return boot + ticks / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def running(proc='/proc'):
    """(name, since) of the game that runs, the one started first; None without one. The name may be '' and the
    time None. It is a process, not a proof that somebody plays: a game left open counts too."""
    found = [(name_of(cmd), started(proc, pid)) for pid, cmd in _found(proc)]
    if not found:
        return None
    return min(found, key=lambda x: (not x[0], x[1] is None, x[1] or 0))


def native(pid_dir):
    """A Linux program that only has an .exe name (opencode's CLI): its own file is the .exe.
    Wine runs every Windows program under its preloader, so there the binary is wine*-preloader. The kernel
    writes " (deleted)" behind a file that an update has replaced under the running program."""
    try:
        return os.readlink(f'{pid_dir}/exe').removesuffix(' (deleted)').lower().endswith('.exe')
    except OSError:
        return False
