"""Cross-platform interprocess file locking and durable file replacement.

A thread lock is not sufficient for the canonical workspace: several MCP
clients (Codex, Claude Code, a terminal running ``scripts/doctor.py``) can hold
the same workspace directory at the same time, each in its own process. The
lock here is advisory but process-wide, and it is reentrant per thread so that
nested workspace calls do not deadlock. Another thread of the same process
waits for it like another process does, and as long.

The module also carries the durability primitives used by every commit:
``fsync`` on the written file, ``fsync`` on the containing directory where the
platform supports it, and a rename-based replacement so that a crash leaves
either the old file or the new file, never a partial one.
"""

from __future__ import annotations

import errno
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

if os.name == "nt":  # pragma: no cover - platform specific
    import msvcrt
else:
    import fcntl


class LockTimeout(TimeoutError):
    """Raised when an interprocess lock could not be acquired in time."""


def _lock_handle(handle: IO[bytes], *, blocking: bool) -> bool:
    if os.name == "nt":  # pragma: no cover - platform specific
        # mypy on a non-Windows platform cannot see msvcrt's members; the
        # branch is guarded by os.name at run time.
        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK  # type: ignore[attr-defined]
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), mode, 1)  # type: ignore[attr-defined]
            return True
        except OSError:
            return False
    flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
    try:
        fcntl.flock(handle.fileno(), flags)
        return True
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            return False
        raise


def _unlock_handle(handle: IO[bytes]) -> None:
    if os.name == "nt":  # pragma: no cover - platform specific
        try:
            handle.seek(0)
            msvcrt.locking(  # type: ignore[attr-defined]
                handle.fileno(), msvcrt.LK_UNLCK, 1  # type: ignore[attr-defined]
            )
        except OSError:
            pass
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


class InterProcessLock:
    """Reentrant, advisory, interprocess lock backed by a lock file.

    The lock file records the owning process id purely for diagnostics. An
    abandoned lock file is *not* treated as a held lock: the operating system
    releases ``flock``/``LockFile`` ranges when the owning process dies, so a
    stale file is acquired normally on the next attempt. That is what makes
    recovery after a crashed writer automatic instead of manual.
    """

    def __init__(self, path: str | Path, *, timeout: float = 30.0, poll: float = 0.02) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self.poll = poll
        self._thread_lock = threading.RLock()
        self._handle: IO[bytes] | None = None
        self._depth = 0

    @property
    def held(self) -> bool:
        return self._depth > 0

    def acquire(self, *, timeout: float | None = None) -> None:
        limit = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + max(0.0, limit)
        # The timeout covers the wait for another thread of this process too:
        # the server runs tools in worker threads, and one holding the lock
        # through a long export must not stall the others without an answer.
        if not self._thread_lock.acquire(timeout=max(0.0, limit)):
            raise LockTimeout(
                f"Could not acquire the workspace lock at {self.path} within "
                f"{limit:g} seconds. Another request of this server is writing."
            )
        if self._depth:
            self._depth += 1
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.path.open("a+b")
        except BaseException:
            self._thread_lock.release()
            raise
        try:
            while True:
                if _lock_handle(handle, blocking=False):
                    break
                if time.monotonic() >= deadline:
                    raise LockTimeout(
                        f"Could not acquire the workspace lock at {self.path} "
                        f"within {limit:g} seconds. Another process is writing."
                    )
                time.sleep(self.poll)
        except BaseException:
            handle.close()
            self._thread_lock.release()
            raise
        try:
            handle.seek(0)
            handle.truncate(0)
            handle.write(f"{os.getpid()}\n".encode())
            handle.flush()
            os.fsync(handle.fileno())
        except OSError:
            pass
        self._handle = handle
        self._depth = 1

    def release(self) -> None:
        if not self._depth:
            # Nothing was acquired, so the thread lock must not be touched
            # either; releasing it here would mask this error with a confusing
            # "cannot release un-acquired lock".
            raise RuntimeError("release() called on an unheld lock")
        self._depth -= 1
        if self._depth == 0 and self._handle is not None:
            _unlock_handle(self._handle)
            self._handle.close()
            self._handle = None
        self._thread_lock.release()

    @contextmanager
    def __call__(self, *, timeout: float | None = None) -> Iterator[InterProcessLock]:
        self.acquire(timeout=timeout)
        try:
            yield self
        finally:
            self.release()

    def __enter__(self) -> InterProcessLock:
        self.acquire()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.release()


def fsync_directory(path: Path) -> None:
    """Flush a directory entry so a rename survives a power loss.

    Windows offers no directory handle for ``fsync``; the call is skipped there
    rather than emulated, and the rename itself remains atomic.
    """
    if os.name == "nt":  # pragma: no cover - platform specific
        return
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_text_durably(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Write ``content`` to ``path`` atomically and durably.

    The data is written to a sibling temporary file, flushed to stable storage,
    then renamed over the target. The containing directory is flushed so the
    rename itself is durable.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    try:
        with temporary.open("w", encoding=encoding, newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass
