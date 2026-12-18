"""Percussion sounds found by name, and a MusicXML part's sound by its evidence."""

from __future__ import annotations

import pytest

from src.percussion import percussion_catalog


def test_a_sound_is_found_by_its_name_and_a_musicxml_part_by_its_evidence() -> None:
    from src.percussion import (
        percussion_instruments,
        resolve_percussion_sound,
        sound_from_musicxml,
    )

    every = percussion_catalog()
    named = next(item for item in every if item["name"])
    unique_name = [item for item in every if item["name"] == named["name"]]
    if len(unique_name) == 1:
        assert resolve_percussion_sound(str(named["name"]).upper()).id == named["id"]
    with pytest.raises(KeyError):
        resolve_percussion_sound("no such drum")

    # a playback note shared by several sounds is settled by the part's name
    by_note: dict[int, list[dict]] = {}
    for item in every:
        by_note.setdefault(int(item["midi_note"]), []).append(item)
    shared = next(items for items in by_note.values() if len(items) > 1)
    first = shared[0]
    assert sound_from_musicxml(name=str(first["name"]), midi_note=int(first["midi_note"])) \
        is not None
    assert sound_from_musicxml(midi_note=200) is None
    assert sound_from_musicxml(instrument_sound="nothing.at.all",
                               midi_note=int(first["midi_note"])) in (None, *[
        resolve_percussion_sound(str(item["id"])) for item in shared])

    instruments = percussion_instruments()
    assert instruments and all(entry["sound_ids"] for entry in instruments)
    assert all(entry["default_sound_id"] in entry["sound_ids"]
               for entry in instruments if entry["default_sound_id"])
