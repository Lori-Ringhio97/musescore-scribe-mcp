"""Structured, paginated score inspection tools."""

from __future__ import annotations

from typing import Any

from ..client import MuseScoreClient
from .common import READ_EXTERNAL, summarize_bridge_result


def setup_inspection_tools(mcp: Any, client: MuseScoreClient) -> None:
    @mcp.tool(title="Get current score metadata", annotations=READ_EXTERNAL)
    async def get_current_score_metadata() -> dict[str, Any]:
        """Read title, file path, parts, staves, measure count, and score revision state."""
        return summarize_bridge_result(
            await client.send_command("getScoreMetadata", read_only=True)
        )

    @mcp.tool(title="Read what is selected in MuseScore", annotations=READ_EXTERNAL)
    async def get_musescore_selection() -> dict[str, Any]:
        """What the person at the score has selected in MuseScore.

        A range selection comes back as ``startMeasure``-``endMeasure`` (one-based,
        as ``get_current_score_range`` takes them) and ``startStaff``-``endStaff``
        (zero-based); a list selection - clicked notes - as its elements, each
        with its staff, voice, measure, and for a note its pitch and both
        spellings. So "correct the bars I selected" is a selection read and a
        range read, not a guess at what was meant.
        """
        return summarize_bridge_result(
            await client.send_command("getSelection", read_only=True)
        )

    @mcp.tool(title="Read a range from the current MuseScore score", annotations=READ_EXTERNAL)
    async def get_current_score_range(
        start_measure: int,
        end_measure: int,
        start_staff: int = 0,
        end_staff: int | None = None,
        include_annotations: bool = True,
    ) -> dict[str, Any]:
        """Return structured notes, rests, pitches, voices, ticks, and annotations.

        Measure numbers are one-based physical indexes in the open MuseScore
        document, not the printed source labels. Staff indexes are zero-based
        because they refer directly to MuseScore's plugin API, and both ends
        are included, as in ``get_musescore_selection``: ``start_staff=0,
        end_staff=0`` reads the first staff.
        """
        if start_measure < 1 or end_measure < start_measure:
            raise ValueError("Invalid measure range")
        if start_staff < 0 or (end_staff is not None and end_staff < start_staff):
            raise ValueError("Invalid staff range: staves are zero-based and "
                             "end_staff cannot come before start_staff")
        return summarize_bridge_result(
            await client.send_command(
                "getScoreRange",
                {
                    "startMeasure": start_measure,
                    "endMeasure": end_measure,
                    "startStaff": start_staff,
                    # The bridge's endStaff is exclusive; this tool's is not.
                    "endStaff": None if end_staff is None else end_staff + 1,
                    "includeAnnotations": include_annotations,
                },
                read_only=True,
            )
        )
