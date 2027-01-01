"""The owner's lost phone rings: a command of their own, named in [wise_one] find_phone_command, does it.

The command rings and returns (0 = it rings), with `--stop` it stops ringing; the last line it prints is what the
owner reads. It is run as it stands in the config, without a shell, and nothing of the model's answer reaches it.
"""
import os
import subprocess

TIMEOUT = 60  # s: it may wait for the phone to answer, and try a second way


def command(sec):
    """The configured command as a list, [] without one."""
    cmd = (sec or {}).get('find_phone_command')
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x for x in cmd):
        return []
    return [os.path.expanduser(cmd[0]), *cmd[1:]]


def ring(sec, stop=False, run=subprocess.run):
    """{'ok': True, 'message'} once the command says so, else {'error'}."""
    cmd = command(sec)
    if not cmd:
        return {'error': 'brak find_phone_command w konfiguracji'}
    try:
        r = run(cmd + (['--stop'] if stop else []), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                errors='replace', timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return {'error': f'polecenie nie skończyło się w {TIMEOUT} s'}
    except OSError as e:
        return {'error': f'{type(e).__name__}: {e}'[:120]}
    said = next((x.strip() for x in reversed((r.stdout or '').splitlines()) if x.strip()), '')[:300]
    return {'ok': True, 'message': said} if r.returncode == 0 else {'error': said or f'kod {r.returncode}'}
