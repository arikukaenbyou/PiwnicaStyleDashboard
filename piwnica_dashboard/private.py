"""Small files of the owner's in the dashboard's state directory: readable by nobody else (0600), replaced
in one step, written by one process at a time."""
import contextlib
import fcntl
import os


def state_dir(env=os.environ):
    return os.path.join(env.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state'), 'piwnica-dashboard')


@contextlib.contextmanager
def held(path):
    """One writer of `path` at a time, also across processes: the dashboard and `piwnica-dashboard talk` in
    a terminal write the same files."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(f'{path}.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing lets the lock go


def write(path, text):
    """The whole file, private (0600), replaced in one step; left as it was when that cannot be done."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            os.fchmod(fd, 0o600)  # a file left behind by an older run keeps its mode otherwise
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)  # no half-written copy stays next to it: on a full disk it would hold the room
        raise


def write_bytes(path, data):
    """Binary equivalent of write(): private (0600), replaced in one step."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as f:
            os.fchmod(fd, 0o600)
            f.write(data)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def append(path, line):
    """One more line at the end of a private file."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as f:
        f.write(line)
