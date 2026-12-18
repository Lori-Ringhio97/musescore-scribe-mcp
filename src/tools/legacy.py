"""Small, safe low-level editing fallback.

The transcription workflow should use atomic score patches. These cursor tools
remain useful for manual corrections after a document has been opened.
"""

from __future__ import annotations

from typing import Any

from ..client import MuseScoreClient
from .common import READ_EXTERNAL, WRITE_EXTERNAL, summarize_bridge_result


def setup_legacy_tools(mcp: Any, client: MuseScoreClient) -> None:
    @mcp.tool(title="Undo the last MuseScore transaction", annotations=WRITE_EXTERNAL)
    async def undo_musescore() -> dict[str, Any]:
        """Request one MuseScore undo.

        MuseScore performs an undo on its own event loop, so the reply confirms
        that the undo was requested rather than that it has already happened.
        Read the score again - with ``get_current_score_range`` or
        ``get_current_score_metadata`` - to see the result.
        """
        return summarize_bridge_result(
            await client.send_command("undo", read_only=False)
        )

    @mcp.tool(title="Redo the last undone MuseScore transaction", annotations=WRITE_EXTERNAL)
    async def redo_musescore() -> dict[str, Any]:
        """Request one MuseScore redo.

        As with ``undo_musescore``, the reply confirms the request; read the
        score again to observe the result.
        """
        return summarize_bridge_result(
            await client.send_command("redo", read_only=False)
        )

    @mcp.tool(title="Add a note at an absolute score location", annotations=WRITE_EXTERNAL)
    async def add_note_at(
        measure: int,
        offset_numerator: int,
        offset_denominator: int,
        pitch: int,
        duration_numerator: int,
        duration_denominator: int,
        staff: int = 0,
        voice: int = 0,
        add_to_chord: bool = False,
    ) -> dict[str, Any]:
        """Insert a MIDI pitch using an absolute measure/offset address."""
        return summarize_bridge_result(
            await client.send_command(
                "addNoteAt",
                {
                    "measure": measure,
                    "offset": {"numerator": offset_numerator, "denominator": offset_denominator},
                    "pitch": pitch,
                    "duration": {"numerator": duration_numerator, "denominator": duration_denominator},
                    "staff": staff,
                    "voice": voice,
                    "addToChord": add_to_chord,
                },
                read_only=False,
            )
        )

    @mcp.tool(title="Add a rest at an absolute score location", annotations=WRITE_EXTERNAL)
    async def add_rest_at(
        measure: int,
        offset_numerator: int,
        offset_denominator: int,
        duration_numerator: int,
        duration_denominator: int,
        staff: int = 0,
        voice: int = 0,
    ) -> dict[str, Any]:
        """Insert a rest using an absolute measure/offset address."""
        return summarize_bridge_result(
            await client.send_command(
                "addRestAt",
                {
                    "measure": measure,
                    "offset": {"numerator": offset_numerator, "denominator": offset_denominator},
                    "duration": {"numerator": duration_numerator, "denominator": duration_denominator},
                    "staff": staff,
                    "voice": voice,
                },
                read_only=False,
            )
        )

    @mcp.tool(title="Append measures in MuseScore", annotations=WRITE_EXTERNAL)
    async def append_measures_in_musescore(count: int = 1) -> dict[str, Any]:
        """Append one or more blank measures to the active MuseScore score."""
        if count < 1 or count > 1000:
            raise ValueError("count must be between 1 and 1000")
        return summarize_bridge_result(
            await client.send_command(
                "appendMeasures", {"count": count}, read_only=False
            )
        )

    @mcp.tool(title="Navigate to a MuseScore measure", annotations=READ_EXTERNAL)
    async def select_measure_in_musescore(measure: int) -> dict[str, Any]:
        """Select a measure in the active score without changing score content."""
        return summarize_bridge_result(
            await client.send_command(
                "selectMeasure", {"measure": measure}, read_only=True
            )
        )
