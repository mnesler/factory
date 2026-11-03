"""Advisory whole-file locks that work on POSIX (fcntl.flock) and Windows (msvcrt.locking)."""

from __future__ import annotations

import os
import sys
import time
from typing import IO

if sys.platform == "win32":
    import msvcrt

    def _fileno(f: int | IO) -> int:
        return f if isinstance(f, int) else f.fileno()

    def _try(fd: int, mode: int) -> None:
        # msvcrt locks from the current position, so pin it to byte 0 for lock and unlock alike.
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, mode, 1)

    def lock_exclusive(f: int | IO) -> None:
        """Block until the lock is held."""
        fd = _fileno(f)
        while True:
            try:
                _try(fd, msvcrt.LK_NBLCK)
                return
            except OSError:
                time.sleep(0.05)

    def try_lock_exclusive(f: int | IO) -> None:
        """Take the lock or raise BlockingIOError."""
        try:
            _try(_fileno(f), msvcrt.LK_NBLCK)
        except OSError as e:
            raise BlockingIOError(str(e)) from None

    def unlock(f: int | IO) -> None:
        _try(_fileno(f), msvcrt.LK_UNLCK)

else:
    import fcntl

    def lock_exclusive(f: int | IO) -> None:
        fcntl.flock(f, fcntl.LOCK_EX)

    def try_lock_exclusive(f: int | IO) -> None:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def unlock(f: int | IO) -> None:
        fcntl.flock(f, fcntl.LOCK_UN)
