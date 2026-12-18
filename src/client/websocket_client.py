"""Reliable request/response WebSocket client for the MuseScore QML bridge."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Mapping
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosed

from ..config import Settings
from ..errors import (
    MuseScoreBridgeError,
    MuseScoreCommandTimeout,
    MuseScoreConnectionError,
    MuseScoreProtocolError,
)

logger = logging.getLogger("MuseScoreMCP.WebSocket")

PROTOCOL_VERSION = "1.0"
ACCEPTED_PROTOCOL_VERSIONS = ("1.0",)


class MuseScoreClient:
    """Serialize bridge commands, correlate replies, and retry safely.

    Read-only commands may be retried once after reconnecting. Write commands are
    retried only when an idempotency key is present; the QML bridge caches the
    result associated with that key, preventing duplicate edits after a lost
    response.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self._websocket: Any | None = None
        self._request_lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._bridge_protocol: str | None = None

    @property
    def connected(self) -> bool:
        return self._websocket is not None

    async def _connect_unlocked(self) -> None:
        if self._websocket is not None:
            return
        try:
            self._websocket = await asyncio.wait_for(
                websockets.connect(
                    self.settings.websocket_uri,
                    open_timeout=self.settings.connect_timeout_seconds,
                    close_timeout=2,
                    # No keepalive. The bridge runs on MuseScore's main thread,
                    # and a legitimate operation blocks that thread: exporting a
                    # large score to PDF, or saving an MSCZ, can take longer than
                    # any reasonable ping timeout. A keepalive would then close a
                    # connection whose command is still running - and because
                    # MuseScore asserts when a plugin replies to a client that has
                    # gone away, that close can crash MuseScore rather than merely
                    # fail. Liveness is enforced by the per-command timeout
                    # instead, which is what the caller actually asked for.
                    ping_interval=None,
                    max_size=self.settings.max_websocket_payload_bytes,
                ),
                timeout=self.settings.connect_timeout_seconds + 1,
            )
            logger.info("Connected to MuseScore bridge at %s", self.settings.websocket_uri)
        except Exception as exc:  # pragma: no cover - depends on local MuseScore
            self._websocket = None
            raise MuseScoreConnectionError(
                f"Unable to connect to the MuseScore bridge at {self.settings.websocket_uri}",
                details=str(exc),
            ) from exc

    async def connect(self) -> dict[str, Any]:
        async with self._connect_lock:
            await self._connect_unlocked()
        return {
            "connected": True,
            "uri": self.settings.websocket_uri,
        }

    async def _reset_socket(self) -> None:
        socket = self._websocket
        self._websocket = None
        if socket is not None:
            try:
                await socket.close()
            except Exception:
                pass

    def _abandon_socket(self) -> None:
        """Drop the connection at once, without waiting for its close handshake.

        For a command that was cancelled while it waited for its reply: the
        bridge still sends that reply, and on the same socket the next command
        would read it as its own. Nothing is awaited, because a cancelled task
        may be cancelled again at its next ``await``.
        """
        socket = self._websocket
        self._websocket = None
        transport = getattr(socket, "transport", None)
        if transport is not None:
            transport.abort()

    @staticmethod
    def _decode_response(raw: str | bytes, request_id: str) -> Any:
        try:
            envelope = json.loads(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise MuseScoreProtocolError(
                "The MuseScore bridge returned invalid JSON.",
                details=str(exc),
            ) from exc

        if not isinstance(envelope, Mapping):
            raise MuseScoreProtocolError("The MuseScore bridge response is not an object.")

        response_protocol = envelope.get("protocolVersion")
        if response_protocol is not None and response_protocol not in ACCEPTED_PROTOCOL_VERSIONS:
            raise MuseScoreProtocolError(
                "The MuseScore bridge response uses an unsupported protocol version. "
                "Reinstall the QML plugin from this release and restart MuseScore.",
                details={
                    "accepted": list(ACCEPTED_PROTOCOL_VERSIONS),
                    "received": response_protocol,
                },
            )

        response_id = envelope.get("requestId")
        if response_id not in (None, "", request_id):
            raise MuseScoreProtocolError(
                "The MuseScore bridge response does not match the request.",
                details={"expected": request_id, "received": response_id},
            )

        status = envelope.get("status")
        if status == "error":
            error = envelope.get("error")
            if isinstance(error, Mapping):
                raise MuseScoreBridgeError(
                    str(error.get("message", "Unknown MuseScore bridge error")),
                    bridge_code=str(error.get("code")) if error.get("code") else None,
                    details=error.get("details"),
                )
            raise MuseScoreBridgeError(str(envelope.get("message", "Unknown MuseScore bridge error")))

        if status == "success":
            result = envelope.get("result")
            if isinstance(result, Mapping) and result.get("error"):
                raise MuseScoreBridgeError(str(result["error"]))
            return result

        raise MuseScoreProtocolError(
            "MuseScore bridge replied without a status",
            details={"keys": sorted(envelope)})

    async def send_command(
        self,
        action: str,
        params: Mapping[str, Any] | None = None,
        *,
        read_only: bool,
        idempotency_key: str | None = None,
        timeout_seconds: float | None = None,
    ) -> Any:
        request_id = str(uuid.uuid4())
        if not read_only and idempotency_key is None:
            idempotency_key = str(uuid.uuid4())

        command: dict[str, Any] = {
            "protocolVersion": PROTOCOL_VERSION,
            "requestId": request_id,
            "action": action,
            "params": dict(params or {}),
        }
        if idempotency_key:
            command["idempotencyKey"] = idempotency_key
        # The session token is transported but never logged.
        if self.settings.session_token:
            command["token"] = self.settings.session_token

        payload = json.dumps(command, ensure_ascii=False, separators=(",", ":"))
        payload_size = len(payload.encode("utf-8"))
        if payload_size > self.settings.max_websocket_payload_bytes:
            raise MuseScoreProtocolError(
                "Command payload exceeds the configured WebSocket limit.",
                details={
                    "bytes": payload_size,
                    "limit": self.settings.max_websocket_payload_bytes,
                },
            )

        # Writes are safe to retry because all writes carry an idempotency key.
        max_attempts = 2 if read_only or idempotency_key else 1
        timeout = timeout_seconds or self.settings.command_timeout_seconds
        last_error: Exception | None = None

        async with self._request_lock:
            for attempt in range(max_attempts):
                try:
                    async with self._connect_lock:
                        await self._connect_unlocked()
                    assert self._websocket is not None
                    logger.debug(
                        "MuseScore command action=%s request_id=%s attempt=%s",
                        action,
                        request_id,
                        attempt + 1,
                    )
                    await asyncio.wait_for(self._websocket.send(payload), timeout=timeout)
                    raw = await asyncio.wait_for(self._websocket.recv(), timeout=timeout)
                    return self._decode_response(raw, request_id)
                except asyncio.TimeoutError as exc:
                    last_error = exc
                    await self._reset_socket()
                    if attempt + 1 >= max_attempts:
                        raise MuseScoreCommandTimeout(
                            f"MuseScore command '{action}' timed out after {timeout:g} seconds."
                        ) from exc
                except (ConnectionClosed, OSError, MuseScoreConnectionError) as exc:
                    last_error = exc
                    await self._reset_socket()
                    if attempt + 1 >= max_attempts:
                        raise MuseScoreConnectionError(
                            f"MuseScore connection failed while executing '{action}'.",
                            details=str(exc),
                        ) from exc
                except asyncio.CancelledError:
                    # the client gave up on this command: its reply must not
                    # be left on the socket for the next one to read
                    self._abandon_socket()
                    raise
                except MuseScoreBridgeError:
                    raise
                except MuseScoreProtocolError:
                    await self._reset_socket()
                    raise
                except Exception as exc:  # pragma: no cover - defensive
                    last_error = exc
                    await self._reset_socket()
                    if attempt + 1 >= max_attempts:
                        raise MuseScoreConnectionError(
                            f"Unexpected MuseScore bridge failure during '{action}'.",
                            details=str(exc),
                        ) from exc

        raise MuseScoreConnectionError(
            f"MuseScore command '{action}' failed.", details=str(last_error)
        )

    async def close(self) -> None:
        async with self._request_lock:
            await self._reset_socket()
            self._bridge_protocol = None
            logger.info("Disconnected from MuseScore bridge")

    async def handshake(self) -> dict[str, Any]:
        """Connect, read capabilities, and confirm protocol compatibility."""
        connection = await self.connect()
        capabilities = await self.send_command("getCapabilities", read_only=True)
        bridge_protocol = None
        if isinstance(capabilities, Mapping):
            bridge_protocol = capabilities.get("protocolVersion")
            accepted = capabilities.get("acceptedProtocolVersions") or []
            if accepted and PROTOCOL_VERSION not in accepted:
                raise MuseScoreProtocolError(
                    "The installed QML bridge does not accept this server's "
                    "protocol version. Reinstall the plugin from this release "
                    "and fully restart MuseScore.",
                    details={
                        "server_protocol": PROTOCOL_VERSION,
                        "bridge_accepts": list(accepted),
                        "bridge_protocol": bridge_protocol,
                    },
                )
        self._bridge_protocol = str(bridge_protocol) if bridge_protocol else None
        return {
            **connection,
            "server_protocol": PROTOCOL_VERSION,
            "bridge_protocol": self._bridge_protocol,
            "capabilities": capabilities,
        }

    @property
    def bridge_protocol(self) -> str | None:
        return self._bridge_protocol
