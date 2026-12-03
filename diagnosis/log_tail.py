"""Bounded reads from an operator-selected regular log file."""
import os
import stat

LOG_TAIL_BYTES = 64 * 1024


def read_log_tail(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError('log is not a regular file')
        start = max(0, info.st_size - LOG_TAIL_BYTES)
        stream.seek(max(0, start - 1))
        at_line_start = not start or stream.read(1) == b'\n'
        data = stream.read(LOG_TAIL_BYTES)
    if not at_line_start:
        _, _, following_lines = data.partition(b'\n')
        if following_lines:
            data = following_lines
    return data.decode('utf-8', errors='replace').splitlines(), info.st_mtime, bool(start)
