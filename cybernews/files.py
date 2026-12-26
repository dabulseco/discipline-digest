"""Saving files safely when other programs use them too."""

import os
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")
PATIENCE = 2  # seconds


def replace(path: Path, to: Path) -> None:
    _patiently(lambda: os.replace(path, to))


def read(path: Path) -> bytes:
    return _patiently(path.read_bytes)


def _patiently(action: Callable[[], T]) -> T:
    """Windows refuses while another program, such as Google Drive, uses a file, so this tries for a while."""
    deadline = time.monotonic() + PATIENCE
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def write(path: Path, data: bytes) -> None:
    """Save a file in one step, so that nobody ever sees half of it."""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_bytes(data)
    replace(temporary, path)


@contextmanager
def lock(path: Path, wait: float = 0) -> Iterator[bool]:
    """Whether this is the only one using the lock. The operating system releases it if the program crashes."""
    with open(path, "a+b") as file:
        deadline = time.monotonic() + wait
        while not (mine := _try_lock(file)) and time.monotonic() < deadline:
            time.sleep(0.02)
        try:
            yield mine
        finally:
            if mine:
                _unlock(file)


if sys.platform == "win32":
    import msvcrt

    def _try_lock(file) -> bool:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(file) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(file) -> bool:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(file) -> None:
        fcntl.flock(file, fcntl.LOCK_UN)
