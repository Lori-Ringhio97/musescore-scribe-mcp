"""A tool's own error message reaches the client, whatever the MCP SDK version.

From SDK 2.3 on, an exception that is not a ``ToolError`` reaches the client
only as "Error executing tool X". The plugin's errors are written for the
caller - a path outside the allow-list, a revision conflict, MuseScore not
found - so they are handed over as ``ToolError``; a crash is left alone.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from src.errors import PathNotAllowedError
from src.tools.common import wrap_tool_registration


class Recorder:
    """Stands in for the server: keeps what was registered."""

    def __init__(self) -> None:
        self.registered: dict[str, object] = {}

    def tool(self, **_options):
        def decorate(fn):
            self.registered[fn.__name__] = fn
            return fn
        return decorate


def register(fail_with: Exception):
    server = wrap_tool_registration(Recorder())

    @server.tool(title="x")
    async def read_part(source_path: str, bars: int = 4) -> dict:
        """Read a part."""
        raise fail_with

    @server.tool(title="y")
    def count_parts(source_path: str) -> int:
        raise fail_with

    return server.registered


@pytest.mark.parametrize("error", [PathNotAllowedError("outside the allow-list"),
                                   ValueError("staff 9 does not exist"),
                                   FileNotFoundError("no such score")])
def test_a_deliberate_error_becomes_a_tool_error_with_its_message(error) -> None:
    tools = register(error)
    with pytest.raises(ToolError, match=str(error).split(":")[0]):
        asyncio.run(tools["read_part"]("a.mscz"))
    with pytest.raises(ToolError):
        tools["count_parts"]("a.mscz")


def test_a_crash_is_not_dressed_up_as_one() -> None:
    tools = register(KeyError("internal"))
    with pytest.raises(KeyError):
        asyncio.run(tools["read_part"]("a.mscz"))


def test_the_tool_keeps_its_name_signature_and_kind() -> None:
    tools = register(ValueError())
    tool = tools["read_part"]
    assert tool.__name__ == "read_part" and tool.__doc__ == "Read a part."
    assert list(inspect.signature(tool).parameters) == ["source_path", "bars"]
    assert inspect.iscoroutinefunction(tool)
    assert not inspect.iscoroutinefunction(tools["count_parts"])


def test_the_details_of_the_plugins_own_error_go_with_it() -> None:
    """"No part matches" is no help without the parts the score has."""
    from src.errors import MuseScoreExportError

    tools = register(MuseScoreExportError(
        "No part of this score matches what was asked for.",
        details={"not_found": ["Oboe"], "available": ["Flauto", "Clarinetto in Si♭"]}))
    with pytest.raises(ToolError) as caught:
        asyncio.run(tools["read_part"]("a.mscz"))
    assert "No part of this score matches" in str(caught.value)
    assert '"available": ["Flauto", "Clarinetto in Si♭"]' in str(caught.value)
