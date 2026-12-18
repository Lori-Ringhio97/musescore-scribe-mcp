"""A long call tells the client it is still working."""

from __future__ import annotations

import asyncio

import pytest

from src.tools.common import keep_alive, report


class Client:
    def __init__(self, fail: bool = False) -> None:
        self.messages: list[tuple[float, float | None, str]] = []
        self.fail = fail

    async def report_progress(self, progress, total=None, message=None) -> None:
        if self.fail:
            raise RuntimeError("the client went away")
        self.messages.append((progress, total, message))


async def slow(value: str, seconds: float) -> str:
    await asyncio.sleep(seconds)
    return value


def test_a_long_call_sends_heartbeats_and_returns_its_result() -> None:
    client = Client()
    result = asyncio.run(keep_alive(client, slow("done", 0.35), "exporting", every=0.1))
    assert result == "done"
    assert len(client.messages) >= 2
    assert [progress for progress, _, _ in client.messages][:2] == [1, 2]
    assert client.messages[0][2].startswith("exporting")


def test_a_quick_call_sends_nothing() -> None:
    client = Client()
    assert asyncio.run(keep_alive(client, slow("done", 0.0), "exporting", every=1.0)) == "done"
    assert client.messages == []


def test_no_context_and_a_broken_client_are_both_harmless() -> None:
    assert asyncio.run(keep_alive(None, slow("done", 0.15), "x", every=0.05)) == "done"
    assert asyncio.run(keep_alive(Client(fail=True), slow("ok", 0.15), "x", every=0.05)) == "ok"
    asyncio.run(report(Client(fail=True), 1, 2, "never raises"))


def test_an_error_in_the_work_reaches_the_caller() -> None:
    async def broken():
        await asyncio.sleep(0.05)
        raise ValueError("bad score")

    with pytest.raises(ValueError, match="bad score"):
        asyncio.run(keep_alive(Client(), broken(), "x", every=0.01))
