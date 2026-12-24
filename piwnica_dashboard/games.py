"""Is a game running? Then the effects switch off -- also while it is windowed or alt-tabbed,
which the fullscreen check alone misses.

Looks for the launchers' own markers in /proc: Steam's `reaper SteamLaunch` (native and Proton
games), Lutris' `lutris-wrapper`, gamescope, and any Windows program under Wine/Proton
(Heroic, plain wine) that is not one of Wine's own background services. A game store left open
on its own (Battle.net in Lutris, often all day in the tray) is not a game: its game shows up as
its own .exe (Wow.exe) once it starts. A native Linux binary named *.exe (opencode) is not Wine.
"""
import os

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


def game_running(proc='/proc'):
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
        if marked(cmd) and not lutris_launcher(cmd):
            return True
        exe = cmd.split(b'\0', 1)[0].replace(b'\\', b'/').rsplit(b'/', 1)[-1].decode(errors='ignore').lower()
        if exe.endswith('.exe') and exe not in WINE_SERVICES and not native(f'{proc}/{pid}'):
            return True
    return False


def native(pid_dir):
    """A Linux program that only has an .exe name (opencode's CLI): its own file is the .exe.
    Wine runs every Windows program under its preloader, so there the binary is wine*-preloader."""
    try:
        return os.readlink(f'{pid_dir}/exe').lower().endswith('.exe')
    except OSError:
        return False
