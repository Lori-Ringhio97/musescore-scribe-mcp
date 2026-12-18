"""Bridge transport: correlation, protocol version, token, idempotency, retries."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from src.client.websocket_client import (
    ACCEPTED_PROTOCOL_VERSIONS,
    PROTOCOL_VERSION,
    MuseScoreClient,
)
from src.errors import (
    MuseScoreBridgeError,
    MuseScoreCommandTimeout,
    MuseScoreConnectionError,
    MuseScoreProtocolError,
)


class FakeSocket:
    """Scripted WebSocket that records what the client sent."""

    def __init__(self, responder=None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.log: list[str] = []
        self.closed = False
        self._responder = responder
        self._pending: str | None = None

    async def send(self, payload: str) -> None:
        command = json.loads(payload)
        self.sent.append(command)
        self.log.append(f"send:{command['action']}")
        responder = self._responder or self._default
        self._pending = responder(command)

    async def recv(self) -> str:
        self.log.append("recv")
        assert self._pending is not None
        pending, self._pending = self._pending, None
        return pending

    async def close(self) -> None:
        self.closed = True

    @staticmethod
    def _default(command: dict[str, Any]) -> str:
        return json.dumps(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "requestId": command["requestId"],
                "status": "success",
                "result": {"echo": command["action"]},
            }
        )


def run(client: MuseScoreClient, socket: FakeSocket, coroutine_factory):
    async def go():
        client._websocket = socket
        return await coroutine_factory()

    return asyncio.run(go())


@pytest.fixture
def client(settings) -> MuseScoreClient:
    return MuseScoreClient(settings)


# ---------------------------------------------------------------- envelopes
def test_command_envelope_carries_protocol_request_id_and_token(client, settings) -> None:
    socket = FakeSocket()
    run(client, socket, lambda: client.send_command("getStatus", read_only=True))
    command = socket.sent[0]
    assert command["protocolVersion"] == PROTOCOL_VERSION
    assert command["action"] == "getStatus"
    assert command["requestId"]
    assert command["token"] == settings.session_token
    assert "idempotencyKey" not in command


def test_write_commands_get_an_idempotency_key(client) -> None:
    socket = FakeSocket()
    run(client, socket, lambda: client.send_command("saveScore", read_only=False))
    assert socket.sent[0]["idempotencyKey"]


def test_supplied_idempotency_key_is_used(client) -> None:
    socket = FakeSocket()
    run(
        client,
        socket,
        lambda: client.send_command("saveScore", read_only=False, idempotency_key="fixed-key"),
    )
    assert socket.sent[0]["idempotencyKey"] == "fixed-key"


def test_no_token_is_sent_when_none_is_configured(make_settings) -> None:
    client = MuseScoreClient(make_settings(session_token=""))
    socket = FakeSocket()
    run(client, socket, lambda: client.send_command("ping", read_only=True))
    assert "token" not in socket.sent[0]


def test_requests_are_serialized(client) -> None:
    socket = FakeSocket()

    async def go():
        client._websocket = socket
        await asyncio.gather(
            client.send_command("saveScore", read_only=False),
            client.send_command("getStatus", read_only=True),
        )

    asyncio.run(go())
    assert socket.log == ["send:saveScore", "recv", "send:getStatus", "recv"]


# ------------------------------------------------------------------ decoding
def test_error_envelope_becomes_a_bridge_error(client) -> None:
    def responder(command):
        return json.dumps(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "requestId": command["requestId"],
                "status": "error",
                "error": {"code": "NO_SCORE", "message": "No score", "details": {"a": 1}},
            }
        )

    socket = FakeSocket(responder)
    with pytest.raises(MuseScoreBridgeError) as excinfo:
        run(client, socket, lambda: client.send_command("saveScore", read_only=False))
    assert excinfo.value.bridge_code == "NO_SCORE"
    assert excinfo.value.as_dict()["details"] == {"a": 1}


def test_mismatched_request_id_is_a_protocol_error(client) -> None:
    def responder(command):
        return json.dumps(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "requestId": "some-other-id",
                "status": "success",
                "result": {},
            }
        )

    socket = FakeSocket(responder)
    with pytest.raises(MuseScoreProtocolError, match="does not match the request"):
        run(client, socket, lambda: client.send_command("getStatus", read_only=True))


def test_unknown_protocol_version_is_rejected(client) -> None:
    def responder(command):
        return json.dumps(
            {
                "protocolVersion": "9.9",
                "requestId": command["requestId"],
                "status": "success",
                "result": {},
            }
        )

    socket = FakeSocket(responder)
    with pytest.raises(MuseScoreProtocolError, match="unsupported protocol version"):
        run(client, socket, lambda: client.send_command("getStatus", read_only=True))


def test_invalid_json_is_a_protocol_error(client) -> None:
    socket = FakeSocket(lambda command: "not json")
    with pytest.raises(MuseScoreProtocolError, match="invalid JSON"):
        run(client, socket, lambda: client.send_command("getStatus", read_only=True))


def test_non_object_response_is_a_protocol_error(client) -> None:
    socket = FakeSocket(lambda command: json.dumps([1, 2, 3]))
    with pytest.raises(MuseScoreProtocolError, match="not an object"):
        run(client, socket, lambda: client.send_command("getStatus", read_only=True))


def test_result_level_error_is_surfaced(client) -> None:
    def responder(command):
        return json.dumps(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "requestId": command["requestId"],
                "status": "success",
                "result": {"error": "something went wrong"},
            }
        )

    socket = FakeSocket(responder)
    with pytest.raises(MuseScoreBridgeError, match="something went wrong"):
        run(client, socket, lambda: client.send_command("getStatus", read_only=True))


# -------------------------------------------------------------------- limits
def test_oversized_payload_is_refused_before_sending(make_settings) -> None:
    client = MuseScoreClient(make_settings(max_websocket_payload_bytes=256))
    socket = FakeSocket()
    with pytest.raises(MuseScoreProtocolError, match="exceeds the configured WebSocket limit"):
        run(
            client,
            socket,
            lambda: client.send_command(
                "applyLiveChunk", {"blob": "x" * 4096}, read_only=False
            ),
        )
    assert socket.sent == []


# ------------------------------------------------------------------ handshake
def test_handshake_reports_the_bridge_protocol(client, monkeypatch) -> None:
    socket = FakeSocket(
        lambda command: json.dumps(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "requestId": command["requestId"],
                "status": "success",
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "acceptedProtocolVersions": [PROTOCOL_VERSION, "4.0"],
                    "bridgeVersion": "5.2.0",
                },
            }
        )
    )

    async def fake_connect():
        client._websocket = socket
        return {"connected": True, "uri": client.settings.websocket_uri}

    monkeypatch.setattr(client, "connect", fake_connect)
    result = asyncio.run(client.handshake())
    assert result["bridge_protocol"] == PROTOCOL_VERSION
    assert result["server_protocol"] == PROTOCOL_VERSION
    assert client.bridge_protocol == PROTOCOL_VERSION


def test_handshake_rejects_an_incompatible_bridge(client, monkeypatch) -> None:
    socket = FakeSocket(
        lambda command: json.dumps(
            {
                "protocolVersion": "1.0",
                "requestId": command["requestId"],
                "status": "success",
                "result": {
                    "protocolVersion": "0.9",
                    "acceptedProtocolVersions": ["0.9"],
                },
            }
        )
    )

    async def fake_connect():
        client._websocket = socket
        return {"connected": True, "uri": client.settings.websocket_uri}

    monkeypatch.setattr(client, "connect", fake_connect)
    with pytest.raises(MuseScoreProtocolError, match="does not accept this server"):
        asyncio.run(client.handshake())


# --------------------------------------------------------- failure handling
def test_timeout_is_reported_after_the_retry(client, monkeypatch) -> None:
    class TimeoutSocket(FakeSocket):
        async def recv(self):
            self.log.append("recv")
            raise asyncio.TimeoutError

    socket = TimeoutSocket()

    async def reconnect():
        # The retry reconnects; reinstall the same failing socket so the
        # timeout, rather than a connection error, is what surfaces.
        client._websocket = socket

    monkeypatch.setattr(client, "_connect_unlocked", reconnect)

    async def go():
        client._websocket = socket
        with pytest.raises(MuseScoreCommandTimeout, match="timed out"):
            await client.send_command("getStatus", read_only=True)

    asyncio.run(go())
    # A read-only command is retried once, so two attempts were made.
    assert socket.log.count("send:getStatus") == 2


def test_write_commands_are_retried_because_they_carry_an_idempotency_key(
    client, monkeypatch
) -> None:
    attempts = {"count": 0}

    class FlakySocket(FakeSocket):
        async def recv(self):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise ConnectionResetError("dropped")
            return await super().recv()

    socket = FlakySocket()

    async def reconnect():
        client._websocket = socket

    monkeypatch.setattr(client, "_connect_unlocked", reconnect)

    async def go():
        client._websocket = socket
        return await client.send_command("saveScore", read_only=False)

    result = asyncio.run(go())
    assert result == {"echo": "saveScore"}
    # The same idempotency key is presented both times, so the bridge can
    # return the cached result instead of writing twice.
    assert len(socket.sent) == 2
    assert socket.sent[0]["idempotencyKey"] == socket.sent[1]["idempotencyKey"]


def test_connection_failure_is_reported(client) -> None:
    class BrokenSocket(FakeSocket):
        async def send(self, payload):
            raise OSError("socket gone")

    socket = BrokenSocket()

    async def go():
        client._websocket = socket
        with pytest.raises(MuseScoreConnectionError, match="connection failed"):
            await client.send_command("getStatus", read_only=True)

    asyncio.run(go())


def test_close_clears_the_socket_and_protocol(client) -> None:
    socket = FakeSocket()

    async def go():
        client._websocket = socket
        client._bridge_protocol = PROTOCOL_VERSION
        await client.close()

    asyncio.run(go())
    assert socket.closed is True
    assert client.connected is False
    assert client.bridge_protocol is None


def test_connected_property_tracks_the_socket(client) -> None:
    assert client.connected is False
    client._websocket = FakeSocket()
    assert client.connected is True


def test_a_cancelled_command_leaves_no_reply_for_the_next_one(client, monkeypatch) -> None:
    """The bridge still answers a command the client gave up on. On the same
    socket the next command would read that answer as its own and fail."""

    class Transport:
        def __init__(self) -> None:
            self.aborted = False

        def abort(self) -> None:
            self.aborted = True

    class SlowSocket(FakeSocket):
        def __init__(self) -> None:
            super().__init__()
            self.transport = Transport()

        async def recv(self):
            await asyncio.sleep(10)          # cancelled long before this ends
            return await super().recv()

    slow, fresh = SlowSocket(), FakeSocket()

    async def reconnect():
        if client._websocket is None:
            client._websocket = fresh

    monkeypatch.setattr(client, "_connect_unlocked", reconnect)

    async def go():
        client._websocket = slow
        waiting = asyncio.create_task(client.send_command("exportScore", read_only=True))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        return await client.send_command("ping", read_only=True)

    assert asyncio.run(go()) == {"echo": "ping"}
    assert slow.transport.aborted
    assert [command["action"] for command in fresh.sent] == ["ping"]
