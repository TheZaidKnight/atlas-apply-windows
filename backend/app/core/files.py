"""Cross-platform file helpers: inter-process locks and atomic replacement (POSIX and Windows)."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

if os.name == "nt":
    import msvcrt

    def _try_lock(fh: IO) -> None:
        fh.seek(0)  # msvcrt locks a byte range from the current position; one byte past EOF is fine
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(fh: IO) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(fh: IO) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fh: IO) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class LockTimeout(TimeoutError):
    """Another process held the lock for longer than the caller was willing to wait."""


def acquire_lock(path: Path, timeout_s: float | None = None, poll_s: float = 0.1) -> IO:
    """Take an exclusive lock on ``path`` (created if missing), shared by every process that uses this file.

    ``timeout_s=None`` waits as long as it takes. The operating system drops the lock if the process dies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")  # noqa: SIM115 - released by release_lock
    deadline = None if timeout_s is None else time.monotonic() + max(0.0, timeout_s)
    while True:
        try:
            _try_lock(handle)
            return handle
        except OSError:
            if deadline is not None and time.monotonic() >= deadline:
                handle.close()
                raise LockTimeout(f"{path} is locked by another process") from None
            time.sleep(poll_s)


def release_lock(handle: IO) -> None:
    try:
        _unlock(handle)
    except OSError:  # pragma: no cover - closing the file releases it anyway
        pass
    handle.close()


@contextmanager
def file_lock(path: Path, timeout_s: float | None = None) -> Iterator[None]:
    handle = acquire_lock(path, timeout_s)
    try:
        yield
    finally:
        release_lock(handle)


def replace_file(src: Path, dest: Path, timeout_s: float = 3.0) -> None:
    """``os.replace`` that waits out short sharing violations.

    Windows refuses to replace a file while anyone has it open (the API serving it, a PDF viewer, a virus
    scanner). POSIX never raises PermissionError for that reason, so there the error is passed on at once."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
