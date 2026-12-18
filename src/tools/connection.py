"""Connection and capability tools."""

from __future__ import annotations

from typing import Any

from ..client import MuseScoreClient
from ..client.websocket_client import PROTOCOL_VERSION
from ..config import Settings
from ..diagnostics import setup_report
from .common import READ_EXTERNAL, READ_ONLY, summarize_bridge_result


def setup_connection_tools(mcp: Any, client: MuseScoreClient, settings: Settings) -> None:
    @mcp.tool(title="Connect to MuseScore", annotations=READ_EXTERNAL)
    async def connect_to_musescore() -> dict[str, Any]:
        """Open the local WebSocket connection to the running MuseScore plugin.

        The handshake confirms that the installed QML bridge speaks a compatible
        protocol version before any command is issued, so a stale plugin fails
        with a clear message instead of misbehaving later.
        """
        handshake = await client.handshake()
        status = await client.send_command("getStatus", read_only=True)
        return {**handshake, "bridge": status}

    @mcp.tool(title="Get MuseScore bridge status", annotations=READ_EXTERNAL)
    async def get_musescore_status() -> dict[str, Any]:
        """Return plugin, MuseScore, score, and transport status without modifying the score."""
        result = await client.send_command("getStatus", read_only=True)
        return summarize_bridge_result(result)

    @mcp.tool(title="Get MuseScore bridge capabilities", annotations=READ_EXTERNAL)
    async def get_musescore_capabilities() -> dict[str, Any]:
        """List protocol features and commands implemented by the installed QML bridge.

        ``nativeReplaceInstrument`` is looked for on the open score, so it is
        false whenever no score is open; ask with the score open.
        """
        result = await client.send_command("getCapabilities", read_only=True)
        return summarize_bridge_result(result)

    @mcp.tool(title="Ping MuseScore", annotations=READ_EXTERNAL)
    async def ping_musescore() -> dict[str, Any]:
        """Check that the QML WebSocket bridge is responsive."""
        result = await client.send_command("ping", read_only=True)
        return summarize_bridge_result(result)

    @mcp.tool(title="Check the installation", annotations=READ_EXTERNAL)
    async def check_musescore_setup(include_bridge: bool = True) -> dict[str, Any]:
        """What this installation can do, and what to change where it cannot.

        Run this first when something does not work, and include its output in
        a bug report. It checks Python and the packages, whether the tools
        that read a PDF page are available (they need numpy and poppler's
        pdftoppm, and are simply absent without them), which MuseScore the
        exports use and whether that version is verified, that the workspace can
        be written, which of your folders the tools may reach, the session
        token, a one-bar run through the score pipeline, and - optionally -
        whether the plugin inside MuseScore answers. Every failed check says
        what to do in plain words. Nothing is edited.
        """
        async def ping() -> Any:
            return await client.send_command("getStatus", read_only=True,
                                             timeout_seconds=5)

        return await setup_report(settings, ping if include_bridge else None)

    @mcp.tool(title="Get MCP runtime configuration", annotations=READ_ONLY)
    def get_musescore_mcp_configuration() -> dict[str, Any]:
        """Show non-secret paths, limits, and connection settings used by this server.

        The session token itself is never returned; only whether one is
        configured.
        """
        return {
            **settings.public_summary(),
            "server_protocol": PROTOCOL_VERSION,
            "bridge_protocol": client.bridge_protocol,
        }
