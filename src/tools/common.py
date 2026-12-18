"""Shared MCP tool annotations and response helpers."""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import typing
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, TypeVar

from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from ..errors import MuseScoreMCPError
from ..score.mscore_file import ScoreFileError
from .parameters import describe

#: What a tool raises on purpose, with a message written for whoever called it:
#: the plugin's own errors, input it cannot use, a file that is not there.
#: From MCP SDK 2.3 on, any other exception reaches the client only as "Error
#: executing tool X" - its text stays on the server, as a crash should - so
#: these are handed over as ``ToolError``, the one kind the SDK passes on
#: whole. On 2.0-2.2 the message read the same either way.
DELIBERATE: tuple[type[Exception], ...] = (MuseScoreMCPError, ScoreFileError,
                                           ValueError, OSError)


#: How much of an error's details goes with its message.
DETAILS_LIMIT = 4000


def explain(error: Exception) -> str:
    """The message a caller sees: the error's text and, for the plugin's own
    errors, the details that say what to do about it - the parts a score does
    have, what MuseScore printed when it failed."""
    text = str(error)
    details = getattr(error, "details", None) if isinstance(error, MuseScoreMCPError) else None
    if details:
        written = json.dumps(details, ensure_ascii=False, default=str)
        if len(written) > DETAILS_LIMIT:
            written = written[:DETAILS_LIMIT] + " ..."
        text = f"{text}\nDetails: {written}"
    return text


def _reporting(fn: Callable[..., Any]) -> Callable[..., Any]:
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def run_async(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except ToolError:
                raise
            except DELIBERATE as error:
                raise ToolError(explain(error)) from error
        return run_async

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except DELIBERATE as error:
            raise ToolError(explain(error)) from error
    return run


T = TypeVar("T")

#: Seconds between "still working" messages during a long MuseScore run.
HEARTBEAT = 5.0


async def report(ctx: Any, progress: float, total: float | None, message: str) -> None:
    """Tell the client how far a long call has got. Silent when it did not ask."""
    if ctx is None:
        return
    try:
        await ctx.report_progress(progress, total, message)
    except Exception:   # progress is a courtesy; it must never fail the call
        pass


async def keep_alive(ctx: Any, work: Awaitable[T], what: str, *,
                     every: float = HEARTBEAT) -> T:
    """Await ``work``, telling the client every few seconds that it is still going.

    A MuseScore conversion or audio export can take a minute. Some clients show
    the messages, and some reset their time-out when one arrives - which is
    the difference between a long export finishing and being abandoned.
    """
    task = asyncio.ensure_future(work)
    beats = 0
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=every)
            if done:
                return task.result()
            beats += 1
            await report(ctx, beats, None, f"{what}: {beats * every:.0f} s")
    finally:
        if not task.done():
            task.cancel()


def described_signature(fn: Callable[..., Any], tool: str) -> inspect.Signature:
    """``fn``'s signature with every parameter carrying its description.

    The SDK reads a parameter's description from ``Annotated[T, Field(...)]``;
    the annotations are resolved here because the tool modules postpone them.
    """
    hints = typing.get_type_hints(fn, include_extras=True)
    signature = inspect.signature(fn)
    parameters = []
    for parameter in signature.parameters.values():
        annotation = hints.get(parameter.name, parameter.annotation)
        text = describe(tool, parameter.name)
        if text:
            annotation = Annotated[annotation, Field(description=text)]
        parameters.append(parameter.replace(annotation=annotation))
    return signature.replace(parameters=parameters,
                             return_annotation=hints.get("return",
                                                         signature.return_annotation))


def wrap_tool_registration(mcp: Any) -> Any:
    """Prepare every tool registered on ``mcp`` from now on.

    Each tool reports its own errors (see :data:`DELIBERATE`) and publishes a
    description for every parameter (``src/tools/parameters.py``). Call before
    the tools are registered. The wrapper keeps the tool's name and docstring.
    """
    register_tool = mcp.tool

    def tool(*args: Any, **kwargs: Any) -> Callable[[Callable[..., Any]], Any]:
        decorate = register_tool(*args, **kwargs)

        def register(fn: Callable[..., Any]) -> Any:
            wrapped = _reporting(fn)
            wrapped.__signature__ = described_signature(  # type: ignore[attr-defined]
                fn, kwargs.get("name") or fn.__name__)
            decorate(wrapped)
            return fn

        return register

    mcp.tool = tool
    return mcp

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
READ_EXTERNAL = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)
WRITE_IDEMPOTENT = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
WRITE_EXTERNAL = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
WRITE_EXTERNAL_IDEMPOTENT = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
DESTRUCTIVE_EXTERNAL = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=True,
)
DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=False,
)


def summarize_bridge_result(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        return result
    return {"result": result}
