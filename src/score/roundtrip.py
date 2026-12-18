"""Musical-invariant comparison for a round trip through MuseScore.

A byte-level or even fingerprint-level comparison is the wrong tool for a trip
through MuseScore: MuseScore renumbers element ids, adds its own layout and
style data, chooses its own beaming, and normalizes some spellings. None of that
is a fidelity problem.

What must survive is the *music*: which instruments exist and how they
transpose, how many measures there are and what they are called, and for every
notated event its position, duration, voice, staff, and - the value a listener
would notice - its sounding pitch. Those are the invariants extracted here.

``compare_invariants`` reports differences as explicit paths so a failure names
the part, measure, and field rather than dumping two documents.
"""

from __future__ import annotations

from typing import Any

from ..models import ScoreSpec
from .transposition import active_instrument_state, pitch_to_midi


def _event_invariant(part: Any, measure: Any, event: Any) -> dict[str, Any]:
    transpose, _ = active_instrument_state(part, measure.number, event.staff, event.offset)
    semitones = transpose.total_chromatic() if transpose else 0
    payload: dict[str, Any] = {
        "kind": event.kind,
        "offset": event.offset,
        "duration": event.duration,
        "voice": event.voice,
        "staff": event.staff,
        "grace": event.grace,
    }
    if event.kind == "note":
        payload["written_midi"] = sorted(pitch_to_midi(pitch) for pitch in event.pitches)
        payload["sounding_midi"] = sorted(
            pitch_to_midi(pitch) + semitones for pitch in event.pitches
        )
        payload["written_spelling"] = sorted(
            f"{pitch.step}{pitch.alter:+d}{pitch.octave}" for pitch in event.pitches
        )
    elif event.kind == "unpitched" and event.unpitched is not None:
        payload["percussion_note"] = event.unpitched.midi_unpitched
        payload["display"] = (
            f"{event.unpitched.display_step}{event.unpitched.display_octave}"
        )
    if event.tuplet is not None:
        payload["tuplet"] = f"{event.tuplet.actual_notes}:{event.tuplet.normal_notes}"
    if event.ties:
        payload["ties"] = sorted(event.ties)
    if event.slurs:
        payload["slurs"] = sorted(mark.type for mark in event.slurs)
    if event.articulations:
        payload["articulations"] = sorted(event.articulations)
    if event.ornaments:
        payload["ornaments"] = sorted(event.ornaments)
    if event.lyrics:
        payload["lyrics"] = [item.text for item in event.lyrics]
    return payload


def _direction_invariant(direction: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kind": direction.kind,
        "offset": direction.offset,
        "staff": direction.staff,
        "value": direction.value,
    }
    if direction.kind == "tempo":
        payload["bpm"] = direction.bpm
        payload["beat_unit"] = direction.beat_unit
        payload["beat_unit_dots"] = direction.beat_unit_dots
    return payload


def _sorted(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import json

    return sorted(items, key=lambda item: json.dumps(item, sort_keys=True, default=str))


#: Directions MuseScore treats as system-level. It re-emits them in every part
#: on export, so they are compared once for the whole score rather than per part.
SYSTEM_DIRECTION_KINDS = frozenset({"tempo", "rehearsal", "segno", "coda"})


def musical_invariants(score: ScoreSpec) -> dict[str, Any]:
    """Extract the values a round trip through MuseScore must preserve."""
    parts: list[dict[str, Any]] = []
    system_directions: list[dict[str, Any]] = []
    for part in score.parts:
        measures: list[dict[str, Any]] = []
        for position, measure in enumerate(part.measures):
            # The first measure always carries the effective key and meter in
            # MusicXML, so the comparison uses the effective values rather than
            # whether the source happened to store them.
            effective_key = measure.key
            effective_time = measure.time
            if position == 0:
                effective_key = measure.key or part.default_key or score.default_key
                effective_time = measure.time or score.default_time
            for direction in measure.directions:
                if direction.kind in SYSTEM_DIRECTION_KINDS:
                    entry = {
                        "measure": measure.label,
                        **_direction_invariant(direction),
                    }
                    entry.pop("staff", None)
                    if entry not in system_directions:
                        system_directions.append(entry)
            measures.append(
                {
                    "label": measure.label,
                    "events": _sorted(
                        [_event_invariant(part, measure, event) for event in measure.events]
                    ),
                    "directions": _sorted(
                        [
                            _direction_invariant(item)
                            for item in measure.directions
                            if item.kind not in SYSTEM_DIRECTION_KINDS
                        ]
                    ),
                    "harmonies": _sorted(
                        [
                            {
                                "offset": item.offset,
                                "root": f"{item.root_step}{item.root_alter:+d}",
                                "kind": item.kind,
                            }
                            for item in measure.harmonies
                        ]
                    ),
                    "instrument_changes": _sorted(
                        [
                            {
                                "offset": item.offset,
                                "staff": item.staff,
                                "chromatic": (
                                    item.transpose.total_chromatic() if item.transpose else 0
                                ),
                            }
                            for item in measure.instrument_changes
                        ]
                    ),
                    "repeats": _sorted(
                        [
                            {
                                "location": item.location,
                                "direction": item.repeat.direction if item.repeat else None,
                                "ending": item.ending.type if item.ending else None,
                            }
                            for item in measure.barlines
                            if item.repeat or item.ending
                        ]
                    ),
                    "time": (
                        f"{effective_time.beats}/{effective_time.beat_type}"
                        if effective_time
                        else None
                    ),
                    "key": effective_key.fifths if effective_key else None,
                }
            )
        parts.append(
            {
                "staves": part.staves,
                "chromatic": part.transpose.total_chromatic() if part.transpose else 0,
                "percussion": part.percussion,
                "measures": measures,
            }
        )
    return {
        "part_count": len(score.parts),
        "staff_total": sum(part.staves for part in score.parts),
        "measure_labels": score.measure_labels(),
        "system_directions": _sorted(system_directions),
        "parts": parts,
    }


def compare_invariants(
    source: dict[str, Any], result: dict[str, Any], *, limit: int = 200
) -> list[dict[str, Any]]:
    """Return explicit paths where two invariant sets differ."""
    differences: list[dict[str, Any]] = []

    def walk(path: str, left: Any, right: Any) -> None:
        if len(differences) >= limit:
            return
        if isinstance(left, dict) and isinstance(right, dict):
            for key in sorted(set(left) | set(right)):
                walk(f"{path}.{key}", left.get(key), right.get(key))
            return
        if isinstance(left, list) and isinstance(right, list):
            if len(left) != len(right):
                differences.append(
                    {"path": f"{path}[count]", "source": len(left), "result": len(right)}
                )
            for index in range(min(len(left), len(right))):
                walk(f"{path}[{index}]", left[index], right[index])
            return
        if left != right:
            differences.append({"path": path, "source": left, "result": right})

    walk("score", source, result)
    return differences


def sounding_pitch_census(score: ScoreSpec) -> list[tuple[int, int]]:
    """Every sounding pitch in the score, as (part position, MIDI) pairs.

    The key is the part's position rather than its id, because MuseScore assigns
    its own part ids on export. This is the smallest statement of "the music is
    unchanged" and is used on its own when a comparison needs to ignore notation
    detail entirely.
    """
    result: list[tuple[int, int]] = []
    for index, part in enumerate(score.parts):
        for measure in part.measures:
            for event in measure.events:
                if event.kind != "note":
                    continue
                transpose, _ = active_instrument_state(
                    part, measure.number, event.staff, event.offset
                )
                semitones = transpose.total_chromatic() if transpose else 0
                for pitch in event.pitches:
                    result.append((index, pitch_to_midi(pitch) + semitones))
    return sorted(result)


__all__ = ["compare_invariants", "musical_invariants", "sounding_pitch_census"]
