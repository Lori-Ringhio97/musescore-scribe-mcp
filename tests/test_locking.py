"""The workspace lock: reentrant in one thread, and bounded in time for every other waiter."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from src.locking import InterProcessLock, LockTimeout


def test_another_thread_waits_no_longer_than_the_timeout(tmp_path: Path) -> None:
    """A worker thread holding the lock through a long export must not stall the
    others without an answer: they get the timeout, as another process would."""
    lock = InterProcessLock(tmp_path / ".workspace.lock", timeout=0.2)
    lock.acquire()
    outcome: list[str] = []

    def other() -> None:
        try:
            lock.acquire()
        except LockTimeout:
            outcome.append("timed out")
        else:
            outcome.append("acquired")
            lock.release()

    thread = threading.Thread(target=other)
    thread.start()
    thread.join(5.0)
    lock.release()
    assert outcome == ["timed out"]


def test_the_thread_that_holds_the_lock_enters_it_again(tmp_path: Path) -> None:
    lock = InterProcessLock(tmp_path / ".workspace.lock", timeout=0.2)
    with lock(), lock():
        assert lock.held
    assert not lock.held


def test_a_lock_file_that_cannot_be_opened_leaves_the_lock_free(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("not a folder", encoding="utf-8")
    lock = InterProcessLock(blocker / ".workspace.lock", timeout=0.2)
    with pytest.raises(OSError):
        lock.acquire()
    # the thread lock was given back: another thread is not kept waiting for it
    outcome: list[bool] = []
    thread = threading.Thread(target=lambda: outcome.append(
        lock._thread_lock.acquire(timeout=1.0)))
    thread.start()
    thread.join(5.0)
    assert outcome == [True]
