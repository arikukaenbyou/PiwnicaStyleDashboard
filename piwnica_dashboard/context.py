"""What is in front of the owner, asked of the X server through xprop. No GTK."""
import re
import subprocess


def active_prop(name, run=subprocess.run):
    """xprop's line for one property of the window that has the focus; '' when there is none."""
    try:
        act = run(['xprop', '-root', '_NET_ACTIVE_WINDOW'], capture_output=True, text=True, timeout=1).stdout
        m = re.search(r'0x[0-9a-f]+', act)
        if not m or int(m.group(0), 16) == 0:
            return ''
        return run(['xprop', '-id', m.group(0), name], capture_output=True, text=True, timeout=1).stdout
    except (OSError, subprocess.SubprocessError):
        return ''
