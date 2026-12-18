"""Live-sync payloads for the MuseScore QML bridge.

The canonical score remains the source of truth. Direct live sync deliberately
uses a small, deterministic subset of the notation model: pitched notes, rests,
chords, unpitched percussion, and a few point directions. The full MusicXML
serializer remains the fidelity path for tuplets, grace notes, spanners,
harmonies, layout details, and other advanced notation.

Three details in this module are easy to get wrong and are therefore explicit.

Pitch transport
    MuseScore stores ``Note.pitch`` as the *sounding* pitch, ``Note.tpc1`` as
    the concert spelling and ``Note.tpc2`` as the written spelling. The payload
    carries all four values separately (``writtenMidi``, ``soundingMidi``,
    ``tpc1``, ``tpc2``) so a transposing part reads correctly, plays correctly,
    and survives a Concert Pitch toggle without being respelled.

Tempo
    A metronome mark is a *beat unit* and a rate, not a bare number.
    ``quarter = 120`` and ``eighth = 120`` are different tempos. The payload
    therefore carries the beat unit, its dots, the printed rate, and the
    derived quarter-note rate that MuseScore's internal tempo needs.

Ownership
    Direct sync writes into a score a person may also be editing. The payload
    states which material the bridge considers its own and whether a
    destructive range replacement was explicitly requested, so unrelated
    annotations and voices are not silently deleted.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal

from ..models import (
    DirectionSpec,
    EventSpec,
    MeasureSpec,
    PartSpec,
    PitchSpec,
    ScoreSpec,
    TransposeSpec,
    parse_fraction,
)
from ..percussion import default_sound, display_to_line, lookup_sound
from .transposition import active_instrument_state, concert_pitch_for, pitch_to_midi, sounding_midi

LIVE_PROTOCOL_VERSION = "1.0"
OwnershipMode = Literal["managed", "range"]


@dataclass(frozen=True, slots=True)
class StaffAddress:
    """Address of a canonical staff in MuseScore's zero-based global staff list."""

    part_index: int
    local_staff: int
    global_staff: int


@dataclass(frozen=True, slots=True)
class MeasureAddress:
    """Map a canonical measure to a one-based physical index."""

    number: int
    label: str
    physical_index: int
    stable_id: str | None = None


_SUPPORTED_POINT_DIRECTIONS = {"dynamic", "words", "rehearsal", "tempo"}

# Whole-note fraction of every MusicXML metronome beat unit.
BEAT_UNIT_WHOLE_NOTES: dict[str, Fraction] = {
    "maxima": Fraction(8, 1),
    "long": Fraction(4, 1),
    "breve": Fraction(2, 1),
    "whole": Fraction(1, 1),
    "half": Fraction(1, 2),
    "quarter": Fraction(1, 4),
    "eighth": Fraction(1, 8),
    "16th": Fraction(1, 16),
    "32nd": Fraction(1, 32),
    "64th": Fraction(1, 64),
    "128th": Fraction(1, 128),
    "256th": Fraction(1, 256),
    "512th": Fraction(1, 512),
    "1024th": Fraction(1, 1024),
}


def dotted_multiplier(dots: int) -> Fraction:
    """Duration multiplier contributed by ``dots`` augmentation dots."""
    result = Fraction(1)
    addition = Fraction(1, 2)
    for _ in range(max(0, dots)):
        result += addition
        addition /= 2
    return result


def beat_unit_in_quarters(beat_unit: str, dots: int = 0) -> Fraction:
    """Length of one metronome beat expressed in quarter notes."""
    base = BEAT_UNIT_WHOLE_NOTES.get(beat_unit)
    if base is None:
        raise ValueError(
            f"Unsupported metronome beat unit {beat_unit!r}; expected one of "
            f"{', '.join(sorted(BEAT_UNIT_WHOLE_NOTES))}"
        )
    return base * dotted_multiplier(dots) * 4


def quarter_notes_per_minute(bpm: float, beat_unit: str = "quarter", dots: int = 0) -> float:
    """Convert a printed metronome mark to quarter notes per minute.

    ``quarter = 120`` is 120, ``eighth = 120`` is 60, ``half = 60`` is 120, and
    a dotted quarter at 72 - the usual 6/8 marking - is 108. MuseScore's
    internal tempo is this value divided by 60.
    """
    return float(bpm) * float(beat_unit_in_quarters(beat_unit, dots))


def musescore_tempo(bpm: float, beat_unit: str = "quarter", dots: int = 0) -> float:
    """MuseScore ``TempoText.tempo`` value, in quarter notes per second."""
    return quarter_notes_per_minute(bpm, beat_unit, dots) / 60.0


def _fraction_payload(value: str | Fraction) -> dict[str, int]:
    fraction = value if isinstance(value, Fraction) else parse_fraction(value)
    return {"numerator": fraction.numerator, "denominator": fraction.denominator}


def tpc_for_pitch(pitch: PitchSpec) -> int:
    """Return MuseScore's tonal pitch class for a spelled pitch.

    MuseScore numbers tonal pitch classes so that ``C`` is 14 and each sharp
    adds 7. The value encodes the letter *and* the accidental, which is why it
    has to be transported separately from the MIDI number.
    """
    natural = {"C": 14, "D": 16, "E": 18, "F": 13, "G": 15, "A": 17, "B": 19}
    return natural[pitch.step] + (7 * pitch.alter)


# Retained for callers that imported the private helper.
_tpc_for_pitch = tpc_for_pitch


def staff_map(score: ScoreSpec) -> dict[tuple[str, int], StaffAddress]:
    """Build a stable canonical-part/staff to global-MuseScore-staff map."""
    result: dict[tuple[str, int], StaffAddress] = {}
    global_staff = 0
    for part_index, part in enumerate(score.parts):
        for local_staff in range(1, part.staves + 1):
            result[(part.id, local_staff)] = StaffAddress(
                part_index=part_index,
                local_staff=local_staff,
                global_staff=global_staff,
            )
            global_staff += 1
    return result


def measure_map(score: ScoreSpec) -> dict[int, MeasureAddress]:
    """Map canonical measure numbers to physical indexes.

    A measure number can repeat when a printed label is split (``1`` then
    ``1a``). Only the first occurrence is reachable through this map; callers
    that must address the later one use :func:`measure_index_map` or the
    document's ``resolve_measure_index``.
    """
    result: dict[int, MeasureAddress] = {}
    for index, measure in enumerate(score.measure_grid(), start=1):
        result.setdefault(
            measure.number,
            MeasureAddress(
                number=measure.number,
                label=measure.label,
                physical_index=index,
                stable_id=measure.stable_id,
            ),
        )
    return result


def measure_index_map(score: ScoreSpec) -> dict[str, MeasureAddress]:
    """Map printed measure labels to physical indexes."""
    result: dict[str, MeasureAddress] = {}
    for index, measure in enumerate(score.measure_grid(), start=1):
        result.setdefault(
            measure.label,
            MeasureAddress(
                number=measure.number,
                label=measure.label,
                physical_index=index,
                stable_id=measure.stable_id,
            ),
        )
    return result


def score_structure_payload(score: ScoreSpec) -> dict[str, Any]:
    """Describe the score structure expected by a live MuseScore session."""
    staves = staff_map(score)
    grid = score.measure_grid()
    return {
        "liveProtocolVersion": LIVE_PROTOCOL_VERSION,
        "documentId": score.document_id,
        "revision": score.revision,
        "schemaVersion": score.schema_version,
        "title": score.title,
        "subtitle": score.subtitle,
        "composer": score.composer,
        "concertPitch": score.concert_pitch,
        "measureCount": len(grid),
        "firstMeasureNumber": grid[0].number if grid else 1,
        "lastMeasureNumber": grid[-1].number if grid else 0,
        "firstMeasureLabel": grid[0].label if grid else "1",
        "lastMeasureLabel": grid[-1].label if grid else "",
        "measureLabels": [measure.label for measure in grid],
        "staffCount": sum(part.staves for part in score.parts),
        "parts": [
            {
                "partIndex": part_index,
                "partId": part.id,
                "name": part.name,
                "abbreviation": part.abbreviation,
                "museScoreInstrumentId": part.musescore_instrument_id,
                "musicXmlInstrumentId": part.musicxml_instrument_id,
                "staffCount": part.staves,
                "firstGlobalStaff": staves[(part.id, 1)].global_staff,
                "percussion": part.percussion,
                "transpose": part.transpose.model_dump(mode="json") if part.transpose else None,
            }
            for part_index, part in enumerate(score.parts)
        ],
    }


def _unpitched_payload(event: EventSpec, part: PartSpec) -> dict[str, Any]:
    """Build the percussion payload for one unpitched event.

    An unpitched note needs three unrelated things at once: a playback note, a
    notated staff position, and a notehead. They are resolved from the event's
    explicit fields when present, then from the named percussion sound, then
    from the part's default sound.
    """
    unpitched = event.unpitched
    assert unpitched is not None
    sound = None
    if unpitched.sound_id:
        sound = lookup_sound(unpitched.sound_id)
    if sound is None and part.musescore_instrument_id:
        sound = default_sound(part.musescore_instrument_id)
    if sound is None:
        sound = default_sound(part.id)

    midi_unpitched = unpitched.midi_unpitched
    if midi_unpitched is None and sound is not None:
        midi_unpitched = sound.midi_unpitched
    if midi_unpitched is None:
        midi_unpitched = part.midi_unpitched
    if midi_unpitched is None:
        # General MIDI acoustic snare, the least surprising audible fallback.
        midi_unpitched = 39

    display_step = unpitched.display_step
    display_octave = unpitched.display_octave
    if sound is not None and unpitched.display_step == "C" and unpitched.display_octave == 5:
        # The model defaults were not overridden, so prefer the mapping.
        display_step = sound.display_step
        display_octave = sound.display_octave

    staff_line = unpitched.staff_line
    if staff_line is None:
        staff_line = (
            sound.staff_line
            if sound is not None
            else display_to_line(display_step, display_octave)
        )
    notehead = unpitched.notehead or (sound.notehead if sound is not None else "normal")
    stem = unpitched.stem or (sound.stem if sound is not None else None)

    return {
        "unpitched": True,
        "midi": midi_unpitched - 1,
        "soundingMidi": midi_unpitched - 1,
        "midiUnpitched": midi_unpitched,
        "tpc": None,
        "tpc1": None,
        "tpc2": None,
        "displayStep": display_step,
        "displayOctave": display_octave,
        "staffLine": staff_line,
        "notehead": notehead,
        "stem": stem,
        # The resolved sound's own id, so an alias reaches MuseScore under the
        # name MuseScore's drumset uses.
        "soundId": sound.id if sound is not None else unpitched.sound_id,
        "percussionName": unpitched.percussion_name
        or (sound.name if sound is not None else None),
        "technique": unpitched.technique or (sound.technique if sound is not None else None),
        "instrumentId": unpitched.instrument_id
        or (sound.musescore_instrument_id if sound is not None else None),
    }


def _event_payload(
    event: EventSpec,
    *,
    part: PartSpec,
    measure: MeasureSpec,
    physical_measure: int,
    address: StaffAddress,
    effective_transpose: TransposeSpec | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    unsupported: list[dict[str, Any]] = []
    if event.grace:
        unsupported.append(
            {
                "type": "grace-note",
                "partId": part.id,
                "measure": measure.number,
                "measureLabel": measure.label,
                "eventId": event.id,
                "message": "Grace notes are available through fidelity MusicXML sync.",
            }
        )
        return None, unsupported
    if event.tuplet or event.tuplet_marks:
        unsupported.append(
            {
                "type": "tuplet",
                "partId": part.id,
                "measure": measure.number,
                "measureLabel": measure.label,
                "eventId": event.id,
                "message": "Tuplet construction is available through fidelity MusicXML sync.",
            }
        )
        return None, unsupported

    payload: dict[str, Any] = {
        "eventId": event.id,
        "kind": event.kind,
        "partId": part.id,
        "partIndex": address.part_index,
        "staff": address.global_staff,
        "localStaff": address.local_staff,
        "voice": event.voice - 1,
        "measure": physical_measure,
        "printedMeasure": measure.number,
        "measureLabel": measure.label,
        "offset": _fraction_payload(event.offset),
        "duration": _fraction_payload(event.duration),
        "dots": event.dots,
    }
    if event.kind == "note":
        if effective_transpose is None:
            effective_transpose, _ = active_instrument_state(
                part, measure.number, event.staff, event.offset
            )
        pitch_payloads = []
        for pitch in event.pitches:
            written_midi = pitch_to_midi(pitch)
            sounding_value = sounding_midi(pitch, effective_transpose)
            concert = concert_pitch_for(
                pitch, effective_transpose, accidental_policy=part.preferred_accidentals
            )
            pitch_payloads.append(
                {
                    # ``midi`` remains for protocol compatibility. New bridges
                    # use soundingMidi for MuseScore's internal Note.pitch and
                    # separate tpc1/tpc2 for concert/written spelling.
                    "midi": sounding_value,
                    "writtenMidi": written_midi,
                    "soundingMidi": sounding_value,
                    "tpc": tpc_for_pitch(pitch),
                    "tpc1": tpc_for_pitch(concert),
                    "tpc2": tpc_for_pitch(pitch),
                    "step": pitch.step,
                    "alter": pitch.alter,
                    "octave": pitch.octave,
                    "concertStep": concert.step,
                    "concertAlter": concert.alter,
                    "concertOctave": concert.octave,
                }
            )
        payload["pitches"] = pitch_payloads
    elif event.kind == "unpitched":
        payload["pitches"] = [_unpitched_payload(event, part)]
        payload["percussion"] = True

    advanced = []
    if event.ties:
        advanced.append("ties")
    if event.slurs:
        advanced.append("slurs")
    if event.articulations:
        advanced.append("articulations")
    if event.ornaments or event.wavy_lines:
        advanced.append("ornaments")
    if event.glissandi:
        advanced.append("glissandi")
    if event.lyrics:
        advanced.append("lyrics")
    if event.beams:
        advanced.append("explicit-beams")
    if event.tremolo or event.arpeggiate or event.fermata:
        advanced.append("advanced-notations")
    if advanced:
        unsupported.append(
            {
                "type": "event-notation",
                "features": sorted(set(advanced)),
                "partId": part.id,
                "measure": measure.number,
                "measureLabel": measure.label,
                "eventId": event.id,
                "message": (
                    "The note/rest is synchronized live; listed notation is "
                    "finalized by fidelity MusicXML sync."
                ),
            }
        )
    return payload, unsupported


def _direction_payload(
    direction: DirectionSpec,
    *,
    part: PartSpec,
    measure: MeasureSpec,
    physical_measure: int,
    address: StaffAddress,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if direction.kind not in _SUPPORTED_POINT_DIRECTIONS:
        return None, [
            {
                "type": "direction",
                "feature": direction.kind,
                "partId": part.id,
                "measure": measure.number,
                "measureLabel": measure.label,
                "directionId": direction.id,
                "message": (
                    "Spanning or advanced directions are finalized by fidelity "
                    "MusicXML sync."
                ),
            }
        ]
    payload: dict[str, Any] = {
        "directionId": direction.id,
        "kind": direction.kind,
        "partId": part.id,
        "partIndex": address.part_index,
        "staff": address.global_staff,
        "localStaff": address.local_staff,
        "voice": (direction.voice - 1) if direction.voice is not None else 0,
        "measure": physical_measure,
        "printedMeasure": measure.number,
        "measureLabel": measure.label,
        "offset": _fraction_payload(direction.offset),
        "placement": direction.placement,
        "value": direction.value,
    }
    if direction.kind == "tempo" and direction.bpm is not None:
        payload.update(
            {
                "bpm": direction.bpm,
                "beatUnit": direction.beat_unit,
                "beatUnitDots": direction.beat_unit_dots,
                # Derived on the Python side so the bridge never has to guess a
                # beat unit. quarterNotesPerMinute is the printed mark converted
                # to quarter notes; museScoreTempo is that value per second,
                # which is exactly what TempoText.tempo expects.
                "quarterNotesPerMinute": quarter_notes_per_minute(
                    direction.bpm, direction.beat_unit, direction.beat_unit_dots
                ),
                "museScoreTempo": musescore_tempo(
                    direction.bpm, direction.beat_unit, direction.beat_unit_dots
                ),
            }
        )
    else:
        payload.update({"bpm": None, "beatUnit": direction.beat_unit, "beatUnitDots": 0})
    return payload, []


def _physical_range(grid: Sequence[MeasureSpec], start_measure: int,
                    end_measure: int) -> tuple[int, int]:
    """The one-based physical indexes a printed range runs over.

    A number can stand on more than one bar - ``1`` and ``1a``, or bar 1 of
    each movement when numbering restarts - so the range is the run that
    starts at the first bar numbered ``start_measure`` and goes on, without
    passing a restart, to the last bar numbered ``end_measure``.
    """
    first = next((index for index, measure in enumerate(grid, start=1)
                  if measure.number == start_measure), None)
    if first is None:
        raise ValueError("Live range is outside the score's canonical measure numbers")
    last: int | None = None
    for index in range(first, len(grid) + 1):
        number = grid[index - 1].number
        if index > first and number < grid[index - 2].number:
            break
        if number > end_measure:
            break
        if number == end_measure:
            last = index
    if last is None:
        raise ValueError("Live range is outside the score's canonical measure numbers")
    return first, last


def build_live_chunk(
    score: ScoreSpec,
    start_measure: int,
    end_measure: int,
    *,
    part_ids: Sequence[str] | None = None,
    clear_range: bool = True,
    ownership: OwnershipMode = "managed",
    replace_range: bool = False,
    dry_run: bool = False,
    start_index: int | None = None,
    end_index: int | None = None,
) -> dict[str, Any]:
    """Convert a canonical range into an idempotent direct-edit payload.

    ``ownership="managed"`` is the safe default: the bridge replaces only
    material it wrote itself in the current session and reports anything it
    left alone. ``ownership="range"`` performs a destructive replacement of the
    whole measure range on the selected staves and therefore also requires
    ``replace_range=True``.

    Every bar is addressed by its physical index, never by its number alone:
    a number can stand on two bars (``1`` and ``1a``, or a restarted
    numbering), and both would otherwise be sent to the first of them.
    ``start_index``/``end_index`` give the physical range directly;
    otherwise it is found from the printed numbers.
    """
    if end_measure < start_measure and (start_index is None or end_index is None):
        raise ValueError("end_measure must not be smaller than start_measure")
    if ownership == "range" and not replace_range:
        raise ValueError(
            "ownership='range' destroys existing content in the requested "
            "measure range; pass replace_range=True to confirm it."
        )
    addresses = staff_map(score)
    grid = score.measure_grid()
    selected_parts = set(part_ids) if part_ids else {part.id for part in score.parts}
    unknown = selected_parts.difference(part.id for part in score.parts)
    if unknown:
        raise KeyError(f"Unknown part ids: {', '.join(sorted(unknown))}")
    if start_index is None or end_index is None:
        start_index, end_index = _physical_range(grid, start_measure, end_measure)
    if not 1 <= start_index <= end_index <= len(grid):
        raise ValueError("Live range is outside the score's canonical measure numbers")

    events: list[dict[str, Any]] = []
    directions: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    for part in score.parts:
        if part.id not in selected_parts:
            continue
        for physical in range(start_index, end_index + 1):
            measure = part.measures[physical - 1]
            for event in measure.events:
                effective_transpose, _ = active_instrument_state(
                    part, measure.number, event.staff, event.offset
                )
                payload, warnings = _event_payload(
                    event,
                    part=part,
                    measure=measure,
                    physical_measure=physical,
                    address=addresses[(part.id, event.staff)],
                    effective_transpose=effective_transpose,
                )
                unsupported.extend(warnings)
                if payload is not None:
                    events.append(payload)
            for direction in measure.directions:
                payload, warnings = _direction_payload(
                    direction,
                    part=part,
                    measure=measure,
                    physical_measure=physical,
                    address=addresses[(part.id, direction.staff)],
                )
                unsupported.extend(warnings)
                if payload is not None:
                    directions.append(payload)
            if measure.harmonies:
                unsupported.append(
                    {
                        "type": "harmony",
                        "partId": part.id,
                        "measure": measure.number,
                        "measureLabel": measure.label,
                        "count": len(measure.harmonies),
                        "message": "Harmony symbols are finalized by fidelity MusicXML sync.",
                    }
                )
            if measure.figured_bass:
                unsupported.append(
                    {
                        "type": "figured-bass",
                        "partId": part.id,
                        "measure": measure.number,
                        "measureLabel": measure.label,
                        "count": len(measure.figured_bass),
                        "message": "Figured bass is finalized by fidelity MusicXML sync.",
                    }
                )
            if measure.instrument_changes:
                unsupported.append(
                    {
                        "type": "instrument-change",
                        "partId": part.id,
                        "measure": measure.number,
                        "measureLabel": measure.label,
                        "count": len(measure.instrument_changes),
                        "message": (
                            "Mid-score instrument changes are finalized by "
                            "fidelity MusicXML sync."
                        ),
                    }
                )

    first_physical, last_physical = start_index, end_index
    global_staves = sorted(
        {
            address.global_staff
            for (part_id, _), address in addresses.items()
            if part_id in selected_parts
        }
    )
    ordered_events = sorted(
        events,
        key=lambda item: (
            item["measure"],
            item["staff"],
            item["voice"],
            Fraction(item["offset"]["numerator"], item["offset"]["denominator"]),
            item["eventId"],
        ),
    )
    ordered_directions = sorted(
        directions,
        key=lambda item: (
            item["measure"],
            item["staff"],
            Fraction(item["offset"]["numerator"], item["offset"]["denominator"]),
            item["directionId"],
        ),
    )
    # The chunk id has to cover the chunk's *content*, not only its address. The
    # bridge deduplicates by this id so that a retried delivery applies once;
    # with an address-only id, two genuinely different rewrites of the same
    # measures at the same revision would collide and the second would be
    # silently dropped. A revision does not always change in between - a caller
    # can build several chunks from one in-memory score.
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "events": ordered_events,
                "directions": ordered_directions,
                "ownership": ownership,
                "replaceRange": bool(replace_range and ownership == "range"),
                "staves": global_staves,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "liveProtocolVersion": LIVE_PROTOCOL_VERSION,
        "documentId": score.document_id,
        "revision": score.revision,
        "chunkId": (
            f"{score.document_id}:r{score.revision}:m{start_measure}-{end_measure}"
            f":p{','.join(sorted(selected_parts))}:{ownership}:{fingerprint}"
        ),
        "contentFingerprint": fingerprint,
        "startMeasure": first_physical,
        "endMeasure": last_physical,
        "startPrintedMeasure": grid[first_physical - 1].number,
        "endPrintedMeasure": grid[last_physical - 1].number,
        "startMeasureLabel": grid[first_physical - 1].label,
        "endMeasureLabel": grid[last_physical - 1].label,
        # ``clearRange`` is retained for older bridges; ``ownership`` and
        # ``replaceRange`` are what a current bridge acts on.
        "clearRange": clear_range and ownership == "range",
        "ownership": ownership,
        "replaceRange": bool(replace_range and ownership == "range"),
        "dryRun": bool(dry_run),
        "staffIndexes": global_staves,
        "events": ordered_events,
        "directions": ordered_directions,
        "unsupported": unsupported,
    }


def iter_live_chunks(
    score: ScoreSpec,
    *,
    start_measure: int | None = None,
    end_measure: int | None = None,
    chunk_measures: int = 4,
    part_ids: Sequence[str] | None = None,
    ownership: OwnershipMode = "managed",
    replace_range: bool = False,
    dry_run: bool = False,
) -> Iterator[dict[str, Any]]:
    """Yield bounded live payloads over canonical printed measure numbers.

    The bars are taken by physical index, each exactly once, so a number that
    stands on two bars sends each of them to its own place.
    """
    if chunk_measures < 1 or chunk_measures > 128:
        raise ValueError("chunk_measures must be between 1 and 128")
    grid = score.measure_grid()
    if not grid:
        return
    selected = [index for index, measure in enumerate(grid, start=1)
                if (start_measure is None or measure.number >= start_measure)
                and (end_measure is None or measure.number <= end_measure)]
    if not selected:
        raise ValueError("Requested live-sync range contains no score measures")
    batches: list[list[int]] = []
    for index in selected:
        if (batches and index == batches[-1][-1] + 1
                and len(batches[-1]) < chunk_measures):
            batches[-1].append(index)
        else:
            batches.append([index])
    for batch in batches:
        yield build_live_chunk(
            score,
            grid[batch[0] - 1].number,
            grid[batch[-1] - 1].number,
            part_ids=part_ids,
            clear_range=True,
            ownership=ownership,
            replace_range=replace_range,
            dry_run=dry_run,
            start_index=batch[0],
            end_index=batch[-1],
        )


def live_scaffold(score: ScoreSpec) -> ScoreSpec:
    """Return a notation-empty copy preserving score structure and attributes."""
    scaffold = deepcopy(score)
    scaffold.metadata = {
        **scaffold.metadata,
        "mcp_live_scaffold": True,
        "mcp_document_id": scaffold.document_id,
        "mcp_revision": scaffold.revision,
    }
    for part in scaffold.parts:
        for measure in part.measures:
            measure.events = []
            measure.directions = []
            measure.harmonies = []
            measure.figured_bass = []
            measure.instrument_changes = []
    return scaffold


# ------------------------------------------------------------- capabilities
#: Which canonical constructs direct mode writes natively, and which must go
#: through the fidelity MusicXML path, as ``get_synchronization_capabilities``
#: reports them. ``adaptive`` preflight does not read this table: it builds the
#: chunks and goes to fidelity mode when any of them reports an unsupported
#: element. A bar's own attributes - pickup length, key, time and clef changes,
#: bar lines, repeats - are carried by the MusicXML scaffold that direct mode
#: opens first, so a score with them can still be synchronized directly.
DIRECT_CAPABILITIES: dict[str, str] = {
    "notes": "direct",
    "rests": "direct",
    "chords": "direct",
    "multiple-voices": "direct",
    "multiple-staves": "direct",
    "unpitched-percussion": "direct",
    "percussion-notehead": "direct",
    "dynamics": "direct",
    "staff-text": "direct",
    "rehearsal-marks": "direct",
    "tempo-text": "direct",
    "transposing-instruments": "direct",
    "octave-transposing-instruments": "direct",
    "concert-pitch-toggle": "direct",
    "dotted-durations": "direct",
    "tuplets": "fidelity",
    "nested-tuplets": "fidelity",
    "grace-notes": "fidelity",
    "acciaccatura": "fidelity",
    "appoggiatura": "fidelity",
    "ties": "fidelity",
    "slurs": "fidelity",
    "articulations": "fidelity",
    "ornaments": "fidelity",
    "tremolos": "fidelity",
    "fermatas": "fidelity",
    "hairpins": "fidelity",
    "octave-lines": "fidelity",
    "trill-lines": "fidelity",
    "glissandi": "fidelity",
    "pedal-lines": "fidelity",
    "dashes": "fidelity",
    "brackets": "fidelity",
    "lyrics": "fidelity",
    "chord-symbols": "fidelity",
    "figured-bass": "fidelity",
    "instrument-changes": "fidelity",
    "clef-changes": "fidelity",
    "key-changes": "fidelity",
    "time-signature-changes": "fidelity",
    "pickup-measures": "fidelity",
    "incomplete-measures": "fidelity",
    "repeats": "fidelity",
    "endings": "fidelity",
    "navigation-marks": "fidelity",
    "multi-measure-rests": "fidelity",
    "system-breaks": "fidelity",
    "page-breaks": "fidelity",
    "cross-measure-spanners": "fidelity",
    "cue-notes": "fidelity",
    "staff-visibility": "fidelity",
    "staff-type": "fidelity",
    "part-groups": "fidelity",
    "divisi-text": "fidelity",
    "explicit-beams": "fidelity",
}


def capability_report() -> dict[str, Any]:
    """Return the direct/fidelity capability table in a client-friendly shape."""
    direct = sorted(name for name, mode in DIRECT_CAPABILITIES.items() if mode == "direct")
    fidelity = sorted(name for name, mode in DIRECT_CAPABILITIES.items() if mode == "fidelity")
    return {
        "liveProtocolVersion": LIVE_PROTOCOL_VERSION,
        "modes": {
            "direct": (
                "Immediate native MuseScore editing for the constructs listed in "
                "direct_constructs. Anything else is reported as unsupported "
                "instead of being dropped."
            ),
            "adaptive": (
                "Preflights the requested range and uses direct mode when every "
                "represented construct is direct-safe, otherwise fidelity mode."
            ),
            "fidelity": (
                "Generates complete MusicXML from the canonical model and loads "
                "it in MuseScore. Carries every construct the schema represents."
            ),
        },
        "direct_constructs": direct,
        "fidelity_constructs": fidelity,
        "counts": {"direct": len(direct), "fidelity": len(fidelity)},
        "ownership": {
            "managed": (
                "Default. Replaces only material the bridge wrote in the current "
                "session and preserves unrelated notes, voices, and annotations."
            ),
            "range": (
                "Destructive. Deletes the requested measure range on the selected "
                "staves. Requires replace_range=true and supports a dry-run "
                "preview."
            ),
        },
    }


__all__ = [
    "BEAT_UNIT_WHOLE_NOTES",
    "DIRECT_CAPABILITIES",
    "LIVE_PROTOCOL_VERSION",
    "MeasureAddress",
    "OwnershipMode",
    "StaffAddress",
    "beat_unit_in_quarters",
    "build_live_chunk",
    "capability_report",
    "dotted_multiplier",
    "iter_live_chunks",
    "live_scaffold",
    "measure_index_map",
    "measure_map",
    "musescore_tempo",
    "quarter_notes_per_minute",
    "score_structure_payload",
    "staff_map",
    "tpc_for_pitch",
]
