#!/usr/bin/env python3
"""Start the MCP server for real and complete an MCP handshake against it.

"The module imports" is not evidence that the server runs. This starts the
server as a separate process over stdio - the transport an MCP client actually
uses - performs the initialize handshake, lists the tools, and calls one tool
that needs no MuseScore. It fails if the server cannot start, cannot answer, or
reports no tools.

It runs with only the runtime requirements installed, which is what a user has,
so a dependency that is really a test-only dependency shows up here.

Usage:

    python scripts/check_server_startup.py
    python scripts/check_server_startup.py --entry-point musescore-mcp
    python scripts/check_server_startup.py --json report.json
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# A tool that must exist and must work without MuseScore. Calling it proves the
# server built its tool surface and can execute one, not merely list names.
PROBE_TOOL = "get_musescore_mcp_configuration"

# A tool that reads files shipped beside the code. Calling it proves an
# installed package carries the documents it serves.
DOCUMENT_TOOL = "get_transcription_method"


def closed_port() -> int:
    """A port that refuses connections, so no probe can reach a live MuseScore."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))
        return int(reserved.getsockname()[1])


def console_script(name: str) -> str | None:
    """The installed console script ``name``, or None.

    ``pip install .`` into a virtual environment puts the script beside that
    environment's interpreter, which is not on PATH unless the environment is
    activated - and CI runs it by path, without activating it. So the folder of
    the running interpreter is searched first, then PATH.
    """
    folder = Path(sys.executable).parent
    for candidate in (name, f"{name}.exe"):
        path = folder / candidate
        if path.is_file():
            return str(path)
    return shutil.which(name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--entry-point",
        default=None,
        help="run this installed console script instead of server.py",
    )
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--json", default=None)
    args = parser.parse_args()

    try:
        import anyio
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client
    except ImportError as error:  # pragma: no cover - environment problem
        raise SystemExit(
            f"the MCP client libraries are not importable: {error}. Install "
            "requirements.txt first."
        ) from error

    if args.entry_point:
        command = console_script(args.entry_point)
        if not command:
            raise SystemExit(
                f"the console script {args.entry_point!r} is neither beside "
                f"{sys.executable} nor on PATH; 'pip install .' should provide it."
            )
        arguments: list[str] = []
    else:
        command = sys.executable
        arguments = [str(ROOT / "server.py")]

    with tempfile.TemporaryDirectory(prefix="mcp-startup-") as directory:
        workspace = Path(directory) / "workspace"
        workspace.mkdir(parents=True)
        environment = dict(os.environ)
        environment.update(
            {
                "MUSESCORE_MCP_WORKSPACE": str(workspace),
                "MUSESCORE_MCP_ALLOWED_ROOTS": str(workspace),
                "MUSESCORE_MCP_LOG_LEVEL": "WARNING",
                # Never let a startup check reach a MuseScore a person has open.
                "MUSESCORE_MCP_PORT": str(closed_port()),
                "MUSESCORE_MCP_CONNECT_TIMEOUT": "1",
            }
        )
        if args.entry_point:
            # The installed package, not this checkout: with the checkout on
            # the path or as the working folder, a file left out of the wheel
            # would still be found and the check would pass for the wrong
            # reason.
            environment.pop("PYTHONPATH", None)
            working = directory
        else:
            environment["PYTHONPATH"] = str(ROOT)
            working = str(ROOT)
        parameters = StdioServerParameters(
            command=command, args=arguments, env=environment, cwd=working
        )

        async def main_async() -> dict[str, Any]:
            with anyio.fail_after(args.timeout):
                async with stdio_client(parameters) as (read, write):
                    async with ClientSession(read, write) as session:
                        initialized = await session.initialize()
                        listing = await session.list_tools()
                        names = sorted(tool.name for tool in listing.tools)
                        if PROBE_TOOL not in names:
                            raise SystemExit(
                                f"the server did not expose {PROBE_TOOL!r}; it "
                                f"listed {len(names)} tool(s)."
                            )
                        for probe in (PROBE_TOOL, DOCUMENT_TOOL):
                            called = await session.call_tool(probe, {})
                            if called.is_error:
                                text = called.content[0].text if called.content else ""
                                raise SystemExit(f"{probe} failed: {text[:500]}")
                        missing = [
                            tool.name for tool in listing.tools if not tool.description
                        ]
                        if missing:
                            raise SystemExit(
                                f"{len(missing)} tool(s) have no description: "
                                f"{missing[:5]}"
                            )
                        return {
                            "server_name": initialized.server_info.name,
                            "server_version": initialized.server_info.version,
                            "protocol_version": str(initialized.protocol_version),
                            "tool_count": len(names),
                            "probe_tools": [PROBE_TOOL, DOCUMENT_TOOL],
                            "command": [command, *arguments],
                        }

        report = anyio.run(main_async)

    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        f"{report['server_name']} {report['server_version']} started over stdio, "
        f"protocol {report['protocol_version']}, {report['tool_count']} tools, "
        f"{PROBE_TOOL} and {DOCUMENT_TOOL} answered"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
