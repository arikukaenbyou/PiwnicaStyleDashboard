"""What the owner is doing right now, for Wise One's questions (wise_one.py): the program in front, a game, the
project whose T3 Code thread was looked at last and how many threads are at work.

No GTK. The threads come with the T3 collector's answer (collect/t3code.py); front_app() asks the X server
once per new question. Only the window's class is read, never its title: titles name documents and chats.
"""
import ctypes
import re
import subprocess

APPS = {  # lower-case window class: what to call it
    'code': 'VS Code', 'code-oss': 'VS Code', 'vscodium': 'VS Code', 'com.t3tools.t3code': 'T3 Code',
    'xfce4-terminal': 'terminal', 'kitty': 'terminal', 'alacritty': 'terminal', 'xterm': 'terminal',
    'firefox': 'Firefox', 'chromium': 'Chromium', 'google-chrome': 'Chrome', 'vesktop': 'Discord', 'discord': 'Discord',
    'net.lutris.lutris': 'Lutris', 'steam': 'Steam', 'obs': 'OBS', 'thunar': 'pliki',
}
# the desktop and its parts: nothing is in front of the owner then
DESKTOP = {'xfdesktop', 'xfce4-panel', 'xfce4-notifyd', '__main__.py'}


def active_prop(name, run=subprocess.run):
    """xprop's line for one property of the window that has the focus; '' when there is none."""
    try:
        act = run(['xprop', '-root', '_NET_ACTIVE_WINDOW'], capture_output=True, text=True, timeout=1).stdout
        m = re.search(r'0x[0-9a-f]+', act)
        if not m or int(m.group(0), 16) == 0:
            return ''
        return run(['xprop', '-id', m.group(0), name], capture_output=True, text=True, timeout=1).stdout
    except (OSError, subprocess.SubprocessError, ValueError):  # ValueError: a name that is not UTF-8
        return ''


def front_app(run=subprocess.run):
    """What the program in front is called ('VS Code'), or None."""
    names = re.findall(r'"([^"]*)"', active_prop('WM_CLASS', run))
    cls = names[-1].strip() if names else ''
    if not cls or cls.lower() in DESKTOP:
        return None
    return APPS.get(cls.lower(), cls[:24])


class _Idle(ctypes.Structure):  # XScreenSaverInfo
    _fields_ = [('window', ctypes.c_ulong), ('state', ctypes.c_int), ('kind', ctypes.c_int),
                ('since', ctypes.c_ulong), ('idle', ctypes.c_ulong), ('mask', ctypes.c_ulong)]


def idle_seconds():
    """How long nobody has touched the mouse or the keyboard, or None when X cannot tell (no libXss)."""
    try:
        x, xss = ctypes.CDLL('libX11.so.6'), ctypes.CDLL('libXss.so.1')
    except OSError:
        return None
    x.XOpenDisplay.restype = x.XDefaultRootWindow.restype = ctypes.c_void_p
    x.XDefaultRootWindow.argtypes = x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    xss.XScreenSaverQueryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_Idle)]
    d = x.XOpenDisplay(None)
    if not d:
        return None
    try:
        info = _Idle()
        return info.idle / 1000 if xss.XScreenSaverQueryInfo(d, x.XDefaultRootWindow(d), ctypes.byref(info)) else None
    finally:
        x.XCloseDisplay(d)


def same_project(here, path, name):
    """Is it (a repo at path, or a project called name) the project in hand?"""
    if not here:
        return False
    if path and here.get('path'):
        return path.rstrip('/') == here['path'].rstrip('/')
    return bool(name) and name == here.get('project')


def threads(n):
    """'pracuje 1 wątek', 'pracują 3 wątki', 'pracuje 5 wątków'."""
    if n == 1:
        return 'pracuje 1 wątek'
    return f'pracują {n} wątki' if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else f'pracuje {n} wątków'


def sentence(kind, same, here=None, working=0, app=None, game=False):
    """One short sentence in front of a question, or ''. The first that fits: a game, the project in hand, the
    threads already at work (only for a proposal of one more), the program in front."""
    if game:
        return 'Grasz, więc krótko.'
    if same and here:
        return f'Jesteś przy „{here.get("project") or "tym projekcie"}”, więc to najpierw.'
    if kind == 'task' and working:
        return f'W T3 już {threads(working)}.'
    if app and app != 'T3 Code':
        return f'Przerywam na chwilę ({app}).'
    return ''
