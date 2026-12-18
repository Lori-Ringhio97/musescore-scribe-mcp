"""MuseScore file lifecycle tools with verified postconditions.

A MuseScore command returning without raising is not evidence that anything was
written. Every operation here records the observable state before the command,
issues it, and then checks the state afterwards:

* the active score's path and dirty flag, reported by the bridge,
* the target file's existence, size, and modification time, checked directly by
  this process.

If the expected artifact is missing, unchanged, or the score is still dirty
after a save, the tool raises :class:`~src.errors.PostconditionError` instead of
reporting success. A cancelled dialog, a read-only directory, and a silent
MuseScore failure all surface as errors rather than as false success.

Opening and closing a score are verified here rather than in the plugin, because
MuseScore performs a project open or close on its own event loop: when a plugin's
command handler returns, ``curScore`` is still the score that was current before.
The plugin therefore reports what it requested, and this module polls MuseScore
until the requested state is observable - or reports a failure. A plugin cannot
do the waiting itself; blocking its handler would stop the very event loop that
carries out the operation, which in turn makes the caller time out and, because
MuseScore asserts when a plugin replies to a client that has gone away, can
crash the application.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from ..client import MuseScoreClient
from ..config import Settings
from ..errors import PostconditionError
from ..score.formats import output_format_for_path
from .common import (
    DESTRUCTIVE_EXTERNAL,
    READ_EXTERNAL,
    WRITE_EXTERNAL,
    WRITE_EXTERNAL_IDEMPOTENT,
    summarize_bridge_result,
)

_format_from_path = output_format_for_path

# MuseScore writes asynchronously in some code paths; the file is polled briefly
# rather than checked once, so a slow disk does not look like a failure.
_POSTCONDITION_TIMEOUT_SECONDS = 10.0
_POSTCONDITION_POLL_SECONDS = 0.1
# A concert-pitch switch MuseScore accepts shows within a fraction of a second.
_CONCERT_PITCH_TIMEOUT_SECONDS = 3.0


def file_state(path: Path) -> dict[str, Any]:
    """Observable state of a file, used on both sides of an operation."""
    try:
        stat = path.stat()
    except OSError:
        return {"path": str(path), "exists": False, "bytes": None, "modified": None}
    return {
        "path": str(path),
        "exists": True,
        "bytes": stat.st_size,
        "modified": stat.st_mtime,
    }


def _await_file(path: Path, *, previous: dict[str, Any]) -> dict[str, Any]:
    """Wait briefly for ``path`` to appear or change, then report its state."""
    deadline = time.monotonic() + _POSTCONDITION_TIMEOUT_SECONDS
    state = file_state(path)
    while time.monotonic() < deadline:
        state = file_state(path)
        if state["exists"] and state["bytes"]:
            changed = (
                not previous["exists"]
                or state["bytes"] != previous["bytes"]
                or (state["modified"] or 0) > (previous["modified"] or 0)
            )
            if changed:
                return state
        time.sleep(_POSTCONDITION_POLL_SECONDS)
    return state


async def _await_current_score(
    client: MuseScoreClient,
    *,
    predicate,
    description: str,
    timeout: float | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Poll MuseScore's status until ``predicate`` accepts it.

    Returns whether the state was reached and the last status seen, so a caller
    can report both what it wanted and what MuseScore actually had. The default
    timeout is read when the poll starts, so a test can shorten it.
    """
    if timeout is None:
        timeout = _POSTCONDITION_TIMEOUT_SECONDS
    deadline = time.monotonic() + timeout
    status: dict[str, Any] = {}
    while True:
        raw = await client.send_command("getStatus", read_only=True)
        status = raw if isinstance(raw, dict) else {}
        if predicate(status):
            return True, status
        if time.monotonic() >= deadline:
            return False, status
        # await, not time.sleep: blocking the event loop here would also block
        # the transport this poll depends on.
        await asyncio.sleep(_POSTCONDITION_POLL_SECONDS)


def _current_score(status: dict[str, Any]) -> dict[str, Any]:
    current = status.get("currentScore")
    return current if isinstance(current, dict) else {}


async def await_opened_score(
    client: MuseScoreClient, source: Path, opened: Any
) -> dict[str, Any]:
    """Wait until the score an ``openScore`` reply describes is MuseScore's current one.

    MuseScore makes an opened file current on its event loop, after the plugin
    has replied, and every later command acts on the current score: sending one
    early would act on no score, or on a different one. Returns the status in
    which the opened score was current; raises when it never became current.
    """
    summary = summarize_bridge_result(opened)
    opened_score = summary.get("score")
    if not isinstance(opened_score, dict) or not opened_score.get("measures"):
        raise PostconditionError(
            f"MuseScore reported opening {source} but no score is available.",
            details={"path": str(source), "bridge": summary},
        )
    expected_name = opened_score.get("scoreName")
    expected_measures = opened_score.get("measures")

    def is_current(status: dict[str, Any]) -> bool:
        current = _current_score(status)
        if not status.get("hasCurrentScore") or not current:
            return False
        if expected_name and current.get("scoreName") == expected_name:
            return True
        # A score without a usable name is matched on its shape instead.
        return bool(
            expected_measures
            and current.get("measures") == expected_measures
            and current.get("staves") == opened_score.get("staves")
        )

    became_current, status = await _await_current_score(
        client, predicate=is_current, description="opened score becomes current"
    )
    if not became_current:
        raise PostconditionError(
            f"MuseScore opened {source} but it did not become the active "
            "score, so any edit would go to a different score.",
            details={
                "path": str(source),
                "opened": opened_score,
                "current": _current_score(status),
            },
        )
    return status


async def close_current_and_wait(
    client: MuseScoreClient, *, discard_unsaved_changes: bool
) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    """Ask MuseScore to close the current score and wait for it to go.

    Returns whether it went, the bridge's reply and the last status seen. A
    refusal by the bridge - unsaved changes, or a close it could not carry
    out - is raised as the bridge's error.
    """
    result = summarize_bridge_result(
        await client.send_command(
            "closeCurrentScore",
            {"discardUnsavedChanges": bool(discard_unsaved_changes)},
            read_only=False,
        )
    )
    raw_before = result.get("before")
    before: dict[str, Any] = raw_before if isinstance(raw_before, dict) else {}

    # Compare on whichever identifying fields the bridge actually reported.
    # Comparing a field the bridge left out would make any score look like a
    # different one, and report a close that never happened as success.
    identifying = [
        key for key in ("path", "scoreName", "measures") if before.get(key) is not None
    ]

    def is_gone(status: dict[str, Any]) -> bool:
        if not status.get("hasCurrentScore"):
            return True
        current = _current_score(status)
        return any(current.get(key) != before.get(key) for key in identifying)

    # MuseScore closes a project on its event loop, so the plugin's reply
    # says only what it requested. Wait for the score to actually go away.
    closed, status = await _await_current_score(
        client, predicate=is_gone, description="score closes"
    )
    return closed, result, status


def verify_written_file(
    path: Path,
    *,
    before: dict[str, Any],
    operation: str,
    bridge_result: Any,
) -> dict[str, Any]:
    """Confirm that ``operation`` actually produced or updated ``path``."""
    after = _await_file(path, previous=before)
    if not after["exists"]:
        raise PostconditionError(
            f"{operation} reported success but no file was written to {path}. "
            "The operation was cancelled, or MuseScore could not write there.",
            details={"operation": operation, "before": before, "after": after,
                     "bridge": bridge_result},
        )
    if not after["bytes"]:
        raise PostconditionError(
            f"{operation} produced an empty file at {path}.",
            details={"operation": operation, "before": before, "after": after,
                     "bridge": bridge_result},
        )
    unchanged = (
        before["exists"]
        and after["bytes"] == before["bytes"]
        and (after["modified"] or 0) <= (before["modified"] or 0)
    )
    if unchanged:
        raise PostconditionError(
            f"{operation} did not change the existing file at {path}; its size and "
            "modification time are unchanged, so nothing was written.",
            details={"operation": operation, "before": before, "after": after,
                     "bridge": bridge_result},
        )
    return after


def setup_lifecycle_tools(mcp: Any, client: MuseScoreClient, settings: Settings) -> None:
    @mcp.tool(title="List open MuseScore scores", annotations=READ_EXTERNAL)
    async def list_open_scores() -> dict[str, Any]:
        """List all scores visible to the running MuseScore plugin context."""
        return summarize_bridge_result(
            await client.send_command("listOpenScores", read_only=True)
        )

    @mcp.tool(title="Open a score in MuseScore", annotations=WRITE_EXTERNAL)
    async def open_score_in_musescore(path: str) -> dict[str, Any]:
        """Open an MSCZ, MusicXML, MIDI, or other MuseScore-supported score file.

        The bridge can only open a file when no score is currently open, because
        MuseScore's plugin API has one active score per plugin context. Close the
        current score first. Score creation for transcription is provided by
        ``create_score`` followed by ``sync_score_to_musescore``.
        """
        source = settings.resolve_allowed_path(path, must_exist=True)
        result = await client.send_command(
            "openScore", {"path": str(source)}, read_only=False
        )
        summary = summarize_bridge_result(result)
        status = await await_opened_score(client, source, result)
        return {
            **summary,
            "requested_path": str(source),
            "became_current": True,
            "current_score": _current_score(status),
        }

    @mcp.tool(title="Save the current MuseScore score", annotations=WRITE_EXTERNAL_IDEMPOTENT)
    async def save_current_score() -> dict[str, Any]:
        """Save the active score to its existing file and verify the result.

        A score that has never been saved has no path; MuseScore's plain Save
        would open a modal dialog, so the bridge refuses it and this tool asks
        you to use ``save_current_score_as`` instead.
        """
        status = await client.send_command("getScoreMetadata", read_only=True)
        current_path = status.get("path") if isinstance(status, dict) else None
        before = file_state(Path(current_path)) if current_path else {
            "path": None, "exists": False, "bytes": None, "modified": None
        }
        result = summarize_bridge_result(
            await client.send_command("saveScore", read_only=False)
        )
        after_state = result.get("after") if isinstance(result, dict) else None
        if isinstance(after_state, dict) and after_state.get("dirty"):
            raise PostconditionError(
                "MuseScore still reports unsaved changes after the save command; "
                "the save did not complete.",
                details={"bridge": result},
            )
        saved_path = None
        if isinstance(after_state, dict):
            saved_path = after_state.get("path")
        saved_path = saved_path or current_path
        file_after = None
        if saved_path:
            file_after = verify_written_file(
                Path(saved_path), before=before, operation="save_current_score",
                bridge_result=result,
            )
        return {
            **result,
            "path_before": current_path,
            "path_after": saved_path,
            "file_before": before,
            "file_after": file_after,
            "verified": True,
        }

    @mcp.tool(title="Write the current score to a new file", annotations=WRITE_EXTERNAL)
    async def save_current_score_as(path: str, format: str | None = None) -> dict[str, Any]:
        """Write the active score to MusicXML, MXL, PDF, PNG, SVG or MIDI.

        MuseScore's plugin API cannot write an ``.mscz``: the bridge refuses it
        with ``WRITE_FORMAT_UNSUPPORTED`` rather than let MuseScore open a dialog
        that blocks it. Save an ``.mscz`` from MuseScore itself, or export the
        file with ``export_score``, which uses MuseScore's command line.

        MuseScore's plugin API writes the requested file but does not necessarily
        rebind the active tab to that new path, so the written file - which this
        tool verifies exists and is non-empty - is the commit result.
        """
        target = settings.resolve_allowed_path(path, create_parent=True)
        output_format = _format_from_path(target, format)
        before = file_state(target)
        result = summarize_bridge_result(
            await client.send_command(
                "saveScoreAs",
                {"path": str(target), "format": output_format},
                read_only=False,
            )
        )
        after = verify_written_file(
            target, before=before, operation="save_current_score_as", bridge_result=result
        )
        return {
            **result,
            "requested_path": str(target),
            "format": output_format,
            "file_before": before,
            "file_after": after,
            "verified": True,
        }

    @mcp.tool(title="Export the current MuseScore score", annotations=WRITE_EXTERNAL)
    async def export_current_score(path: str, format: str | None = None) -> dict[str, Any]:
        """Export the active score to PDF, MusicXML, MXL, MIDI, SVG or PNG.

        MuseScore's plugin API writes no audio and no ``.mscz``; export the
        saved file with ``export_score`` for those, which uses MuseScore's
        command line.
        """
        target = settings.resolve_allowed_path(path, create_parent=True)
        output_format = _format_from_path(target, format)
        before = file_state(target)
        result = summarize_bridge_result(
            await client.send_command(
                "exportScore",
                {"path": str(target), "format": output_format},
                read_only=False,
            )
        )
        after = verify_written_file(
            target, before=before, operation="export_current_score", bridge_result=result
        )
        return {
            **result,
            "requested_path": str(target),
            "format": output_format,
            "file_before": before,
            "file_after": after,
            "verified": True,
        }

    @mcp.tool(title="Close the current MuseScore score", annotations=DESTRUCTIVE_EXTERNAL)
    async def close_current_score(discard_unsaved_changes: bool = False) -> dict[str, Any]:
        """Close the active MuseScore score.

        A score with unsaved changes is not closed unless
        ``discard_unsaved_changes=true`` is passed, so edits are never discarded
        silently.
        """
        closed, result, status = await close_current_and_wait(
            client, discard_unsaved_changes=discard_unsaved_changes
        )
        if not closed:
            raise PostconditionError(
                "MuseScore still reports the same active score after the close "
                "command.",
                details={"bridge": result, "status": status},
            )
        return {
            **result,
            "closed": True,
            "still_has_score": bool(status.get("hasCurrentScore")),
            "current_score": _current_score(status),
            "verified": True,
        }

    @mcp.tool(title="Set MuseScore concert-pitch display", annotations=WRITE_EXTERNAL)
    async def set_musescore_concert_pitch(concert_pitch: bool) -> dict[str, Any]:
        """Toggle MuseScore's Concert Pitch display for the active score.

        Concert-pitch display changes what a transposing part shows, not what it
        sounds. Use it to confirm that written and sounding pitch were
        transported correctly. MuseScore 4.7.5 to 4.7.8 do not let a plugin
        run their concert-pitch action, so there the tool reports that the
        display did not change and the switch is made with MuseScore's own
        Concert pitch button.
        """
        wanted = bool(concert_pitch)
        result = summarize_bridge_result(
            await client.send_command("setConcertPitch", {"concertPitch": wanted},
                                      read_only=False)
        )
        if not isinstance(result, dict):
            return result
        if result.get("toggleRequested"):
            # MuseScore runs the action after the bridge has replied, so the
            # state is read back rather than taken from the reply.
            switched, status = await _await_current_score(
                client,
                predicate=lambda item: _current_score(item).get("concertPitch") == wanted,
                description="concert pitch",
                timeout=_CONCERT_PITCH_TIMEOUT_SECONDS,
            )
            now = _current_score(status).get("concertPitch")
            if not switched:
                raise PostconditionError(
                    "MuseScore did not switch Concert Pitch. It does not let a plugin run "
                    "its concert-pitch action (its log says \"no one can handle the "
                    "action: concert-pitch\"); switch it with MuseScore's own Concert "
                    "pitch button instead.",
                    details={"requested": wanted, "concert_pitch_now": now, "bridge": result},
                )
            return {**result, "concertPitch": now, "changed": True, "verified": True}
        if result.get("concertPitch") is not None and bool(result["concertPitch"]) != wanted:
            raise PostconditionError(
                "MuseScore did not apply the requested concert-pitch state.",
                details={"requested": wanted, "bridge": result},
            )
        return result

    @mcp.tool(title="Set MuseScore score metadata", annotations=WRITE_EXTERNAL)
    async def set_musescore_score_metadata(tags: dict[str, str]) -> dict[str, Any]:
        """Write MuseScore meta tags such as workTitle, composer, or subtitle."""
        if not tags:
            raise ValueError("tags must contain at least one entry")
        return summarize_bridge_result(
            await client.send_command("setScoreMetadata", {"tags": tags}, read_only=False)
        )
