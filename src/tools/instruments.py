"""Instrument catalog, transposition, and playability tools."""

from __future__ import annotations

from typing import Any

from ..instruments import (
    INSTRUMENT_CATALOG,
    get_instrument_profile,
    instrument_families,
    search_instrument_profiles,
)
from ..percussion import percussion_catalog, resolve_percussion_sound
from .common import READ_ONLY


def setup_instrument_tools(mcp: Any) -> None:
    @mcp.tool(title="Search the instrument catalog", annotations=READ_ONLY)
    def search_instruments(
        query: str = "",
        family: str | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Find built-in instrument profiles by name, alias, family, or ID.

        The catalog is a convenience layer for common orchestral, band,
        keyboard, percussion, string, and voice parts. A caller may still create
        an explicit PartSpec for instruments not present in the catalog.
        """
        profiles = search_instrument_profiles(query, limit=max(1, min(limit, 100)))
        if family:
            wanted = family.casefold()
            profiles = [item for item in profiles if wanted in item.family.casefold()]
        return {
            "query": query,
            "family": family,
            "count": len(profiles),
            "instruments": [item.as_dict() for item in profiles],
        }

    @mcp.tool(title="Get an instrument profile", annotations=READ_ONLY)
    def get_instrument(instrument: str) -> dict[str, Any]:
        """Resolve a catalog ID, MuseScore ID, or unambiguous alias."""
        return get_instrument_profile(instrument).as_dict()

    @mcp.tool(title="List instrument families", annotations=READ_ONLY)
    def list_instrument_families() -> dict[str, Any]:
        """Return families represented by the built-in catalog."""
        return {"families": instrument_families(), "instruments": len(INSTRUMENT_CATALOG)}

    @mcp.tool(title="List percussion mappings", annotations=READ_ONLY)
    def list_percussion_sounds(instrument: str | None = None) -> dict[str, Any]:
        """Return the unpitched-percussion mapping table.

        Each entry carries the playback MIDI note, the MusicXML
        ``<midi-unpitched>`` value, the notated staff line, the MusicXML display
        step and octave, the notehead, the stem direction, and the voice. An
        unpitched event can name a sound with ``unpitched.sound_id`` instead of
        restating all of it.
        """
        entries = percussion_catalog()
        if instrument:
            wanted = instrument.strip().casefold()
            entries = [item for item in entries if item["instrument_id"] == wanted]
        return {"instrument": instrument, "count": len(entries), "sounds": entries}

    @mcp.tool(title="Resolve a percussion sound", annotations=READ_ONLY)
    def get_percussion_sound(reference: str) -> dict[str, Any]:
        """Resolve a percussion sound id, an instrument id, or a sound name."""
        return resolve_percussion_sound(reference).as_dict()
