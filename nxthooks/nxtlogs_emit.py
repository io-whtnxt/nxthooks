"""Write safe refusal metadata using the local NxtLogs spool wire contract."""
import base64
import json
import os
import re
import stat
import uuid
from datetime import datetime, timedelta, timezone

from ._paths import state_home

MIN_HEADROOM_SECONDS = 0.1
MAX_LINE = 4096
MAX_DAILY_BYTES = 4 * 1024 * 1024
RETENTION_DAYS = 30



def prune_spool(directory_fd, now):
    cutoff = (now - timedelta(days=RETENTION_DAYS)).date().isoformat()
    for name in os.listdir(directory_fd):
        if not re.fullmatch(r'spool-\d{4}-\d{2}-\d{2}\.jsonl', name) or name[6:16] >= cutoff:
            continue
        try:
            datetime.strptime(name[6:16], '%Y-%m-%d')
            info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                os.unlink(name, dir_fd=directory_fd)
        except (OSError, ValueError):
            continue

def emit_refusal(name: str) -> bool:
    try:
        return _emit_refusal(name)
    except OSError:
        return False


def _emit_refusal(name: str) -> bool:
    if (os.name != 'posix' or not all(hasattr(os, flag) for flag in ('O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK'))
            or os.open not in os.supports_dir_fd):
        return False
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', name):
        return False
    moment = datetime.now(timezone.utc)
    now = moment.strftime('%Y-%m-%dT%H:%M:%SZ')
    event = {'id': base64.urlsafe_b64encode(uuid.uuid4().bytes).decode().rstrip('='),
             'at': now, 'source': 'hook-block', 'kind': 'refusal',
             'title': 'Hook refused action', 'detail': '', 'hook': name, 'severity': 'warning'}
    line = ('\n' + json.dumps(event, separators=(',', ':')) + '\n').encode()
    if len(line) > MAX_LINE:
        return False
    root = state_home() / 'logs' / 'spool'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0) | os.O_NONBLOCK
    directory_fd = os.open(root, flags)
    try:
        info = os.fstat(directory_fd)
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            return False
        prune_spool(directory_fd, moment)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(f'spool-{now[:10]}.jsonl', flags, 0o600, dir_fd=directory_fd)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
                return False
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.fstat(fd).st_size + len(line) > MAX_DAILY_BYTES:
                return False
            return os.write(fd, line) == len(line)
        finally:
            os.close(fd)
    finally:
        os.close(directory_fd)
