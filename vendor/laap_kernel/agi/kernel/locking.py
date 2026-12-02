"""One agent, one process: the exclusive lock on a kernel's state directory.

One agent has one log and one transition gate. A second process on the same
directory would be a second gate for the same identity, so the first thing a
durable kernel does is take this lock, before anything is read or written.

The lock is an advisory file lock (``flock`` on POSIX, ``locking`` on Windows)
and is released when the process exits, so a crash never leaves an agent locked
out of its own state.
"""

from __future__ import annotations

import os
import sys
from typing import TextIO

from laap_kernel.agi.errors import ConfigError

__all__ = ["LOCK_NAME", "hold_state_dir", "release_state_dir"]

LOCK_NAME = "kernel.lock"

if sys.platform == "win32":  # pragma: no cover - Windows only
    import msvcrt

    def _lock(handle: TextIO) -> None:
        # ``locking`` works on the byte at the current position, so put it at a known one.
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle: TextIO) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

else:  # POSIX
    import fcntl

    def _lock(handle: TextIO) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle: TextIO) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _refuse(state_dir: str, exc: OSError) -> ConfigError:
    return ConfigError(
        f"the kernel state at {state_dir!r} is already in use, or its lock file cannot be locked on this "
        f"filesystem ({exc}). One agent has one log: close the other kernel first."
    )


def hold_state_dir(state_dir: str) -> TextIO:
    """Create ``state_dir`` if it does not exist and lock it for this process.

    Returns the handle that holds the lock; hand it to :func:`release_state_dir`.
    A durable kernel that cannot take the lock does not start: on a filesystem
    that refuses to lock, the guarantee would be a hope.
    """
    try:
        os.makedirs(state_dir, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"the kernel state directory {state_dir!r} cannot be created ({exc})") from exc
    path = os.path.join(state_dir, LOCK_NAME)
    # The handle has to outlive this call: the lock is released when the caller closes it.
    handle = open(path, "a+", encoding="utf-8")  # noqa: SIM115
    try:
        _lock(handle)
    except OSError as exc:
        handle.close()
        raise _refuse(state_dir, exc) from exc
    return handle


def release_state_dir(handle: TextIO | None) -> None:
    """Give the directory back. Closing the handle releases the lock whatever happened before."""
    if handle is None:
        return
    try:
        _unlock(handle)
    except (OSError, ValueError):
        pass  # closing the handle releases the lock whatever happened
    finally:
        handle.close()
