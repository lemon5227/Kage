"""What the backend prints, kept in ~/.kage/logs/backend.log, so that a run that ended or hung can be looked at later.

The window reads the same lines through a pipe and forgets them when it closes. Contains what was said: readable by the
user only, never uploaded.
"""
from __future__ import annotations

import faulthandler
import os
from pathlib import Path
import sys
import threading
import time

LARGEST = 2_000_000                             # then it becomes backend.1.log, replacing the one before
_file = None


class _Both:
    """A text stream that also writes whole lines, with the time, to the log."""

    def __init__(self, stream, lock):
        self._stream, self._lock, self._line = stream, lock, ''

    def write(self, text: str) -> int:
        with self._lock:
            *lines, self._line = (self._line + text).split('\n')
            stamp = time.strftime('%m-%d %H:%M:%S')
            try:
                _file.write(''.join(f'{stamp} {line}\n' for line in lines if line.strip()))
            except (OSError, ValueError):
                pass                            # a full disk must not stop Kage
        try:
            return self._stream.write(text)
        except OSError:                         # the window is gone and with it the pipe
            return len(text)

    def flush(self) -> None:
        try:
            self._stream.flush()
        except OSError:
            pass

    def __getattr__(self, name):
        return getattr(self._stream, name)


def start(folder: Path | None = None) -> Path | None:
    """Keep what is printed from now on. Also a crash inside native code (sound, the recognizer)."""
    global _file
    folder = folder or Path.home() / '.kage/logs'
    path = folder / 'backend.log'
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.exists() and path.stat().st_size > LARGEST:
            path.replace(folder / 'backend.1.log')
        _file = open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), 'w', buffering=1, encoding='utf-8')
    except OSError:
        return None
    faulthandler.enable(_file)
    lock = threading.Lock()
    sys.stdout, sys.stderr = _Both(sys.stdout, lock), _Both(sys.stderr, lock)
    print(f'── started, pid {os.getpid()}')
    return path
