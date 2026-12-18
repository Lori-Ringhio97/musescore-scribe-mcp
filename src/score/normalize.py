"""Resolve derived canonical values so a stored document is self-describing.

Several fields can be left out by a caller and derived from the instrument
catalog or the percussion mapping: the transposition of a mid-score instrument
change, and the notated position, notehead, stem, and playback note of an
unpitched percussion event. Leaving them unresolved works until the document is
exported, because the exporter fills them in from the catalog while the stored
document does not state them - so a re-import produces a document that differs
from the original in fields nobody chose.

Resolving them once, at commit time, removes that asymmetry: what is stored is
what is exported, exports are deterministic, and a MusicXML round trip is exact.
An explicitly supplied value is never overwritten.
"""

from __future__ import annotations

from fractions import Fraction

from ..instruments import get_instrument_profile
from ..models import DirectionSpec, ScoreSpec
from ..percussion import default_sound, lookup_sound, sound_at_position
from ..tempo import beat_of, names_a_tempo, returns_to


def resolve_instrument_changes(score: ScoreSpec) -> int:
    """Fill in the transposition and sound of catalog-known instrument changes."""
    resolved = 0
    for part in score.parts:
        for measure in part.measures:
            for change in measure.instrument_changes:
                if change.transpose is not None and change.instrument_sound:
                    continue
                profile = None
                for candidate in (
                    change.instrument_id,
                    change.instrument_sound,
                    change.instrument_name,
                ):
                    if not candidate:
                        continue
                    try:
                        profile = get_instrument_profile(str(candidate))
                        break
                    except (KeyError, ValueError):
                        continue
                if profile is None:
                    continue
                if change.transpose is None:
                    change.transpose = profile.transpose.model_copy(deep=True)
                    resolved += 1
                if not change.instrument_sound and profile.instrument_sound:
                    change.instrument_sound = profile.instrument_sound
                    resolved += 1
                if not change.instrument_name:
                    change.instrument_name = profile.name
    return resolved


def resolve_percussion_events(score: ScoreSpec) -> int:
    """Fill in notation and playback detail for unpitched percussion events."""
    resolved = 0
    for part in score.parts:
        # The part's MuseScore instrument id is the only reliable handle on the
        # percussion mapping. ``part.id`` is a MusicXML part identifier such as
        # "P3", so matching against it would only ever succeed by accident.
        fallback = (
            default_sound(part.musescore_instrument_id)
            if part.musescore_instrument_id
            else None
        )
        one_line = {detail.number for detail in part.staff_details if detail.lines == 1}
        for measure in part.measures:
            for event in measure.events:
                if event.kind != "unpitched" or event.unpitched is None:
                    continue
                unpitched = event.unpitched
                if event.staff in one_line and (
                        unpitched.display_step, unpitched.display_octave) == ("C", 5):
                    # The mapping's positions are those of a kit on five lines;
                    # on a line of its own the instrument is on that line, which
                    # MuseScore and MusicXML count as E4.
                    unpitched.display_step, unpitched.display_octave = "E", 4
                    resolved += 1
                sound = None
                if unpitched.sound_id:
                    sound = lookup_sound(unpitched.sound_id)
                    if sound is None:
                        # A named sound that does not exist is a caller mistake,
                        # and silently ignoring it produces a note with no
                        # playback data and no diagnostic.
                        raise ValueError(
                            f"Unknown percussion sound {unpitched.sound_id!r} on event "
                            f"{event.id!r} in part {part.name!r}. Call "
                            "list_percussion_sounds for the available sound ids."
                        )
                sound = sound or fallback
                if sound is None and unpitched.midi_unpitched is None:
                    # Nothing names the instrument: a recogniser's drum staff,
                    # or a file from a program that writes none. The position
                    # on the staff is the drum, as it is for the player.
                    sound = sound_at_position(
                        unpitched.display_step, unpitched.display_octave,
                        unpitched.notehead or event.notehead)
                if sound is None:
                    if unpitched.midi_unpitched is None:
                        raise ValueError(
                            f"Event {event.id!r} in part {part.name!r} is unpitched "
                            "percussion but names no sound, and no default could be "
                            "derived from the part's instrument "
                            f"({part.musescore_instrument_id or 'unset'!r}). Set "
                            "unpitched.sound_id, or unpitched.midi_unpitched with a "
                            "display position."
                        )
                    continue
                if unpitched.sound_id != sound.id:
                    # Store the canonical id, so an alias is recorded once and a
                    # stored document always names a sound MuseScore knows.
                    unpitched.sound_id = sound.id
                    resolved += 1
                if unpitched.midi_unpitched is None:
                    unpitched.midi_unpitched = sound.midi_unpitched
                    resolved += 1
                if unpitched.percussion_name is None:
                    unpitched.percussion_name = sound.name
                if unpitched.technique is None and sound.technique:
                    unpitched.technique = sound.technique
                if unpitched.notehead is None:
                    unpitched.notehead = sound.notehead
                    resolved += 1
                if unpitched.stem is None:
                    unpitched.stem = sound.stem
                    resolved += 1
                if unpitched.staff_line is None:
                    unpitched.staff_line = sound.staff_line
                    resolved += 1
                # The model's display defaults are "C5"; when the caller did not
                # choose a position, the mapping decides it.
                if (unpitched.display_step, unpitched.display_octave) == ("C", 5) and (
                    sound.display_step,
                    sound.display_octave,
                ) != ("C", 5):
                    unpitched.display_step = sound.display_step
                    unpitched.display_octave = sound.display_octave
                    resolved += 1
    return resolved


def resolve_tuplet_presentation(score: ScoreSpec) -> int:
    """Copy a tuplet's bracket and number display across its whole group.

    MusicXML states them once, on the tuplet notation's start mark, while the
    canonical model carries a ``TupletSpec`` on every note of the group. A
    caller naturally sets them only on the first note; resolving them over the
    group keeps the stored document consistent and the export deterministic.
    """
    resolved = 0
    for part in score.parts:
        for measure in part.measures:
            streams: dict[tuple[int, int], list] = {}
            for event in measure.events:
                streams.setdefault((event.staff, event.voice), []).append(event)
            for stream in streams.values():
                active = None
                for event in stream:
                    starts = any(mark.type == "start" for mark in event.tuplet_marks)
                    stops = any(mark.type == "stop" for mark in event.tuplet_marks)
                    if starts and event.tuplet is not None:
                        active = event.tuplet
                    elif active is not None and event.tuplet is not None:
                        if event.tuplet.bracket is None and active.bracket is not None:
                            event.tuplet.bracket = active.bracket
                            resolved += 1
                        if event.tuplet.show_number is None and active.show_number is not None:
                            event.tuplet.show_number = active.show_number
                            resolved += 1
                        if event.tuplet.placement is None and active.placement is not None:
                            event.tuplet.placement = active.placement
                            resolved += 1
                    if stops:
                        active = None
    return resolved


def resolve_tempo_words(score: ScoreSpec) -> int:
    """Give every tempo heading a metronome mark that plays.

    A page that prints "Allegro moderato" and no number still has a tempo, and
    a score played back at the default 120 is not that tempo. So words that
    name a tempo become a tempo direction with the standard mark for them
    (src/tempo.py), not printed; a mark taken from the words counts the beat
    of the metre it stands in (a dotted quarter in 6/8); and "Tempo I" or
    "a tempo" take the first or the latest tempo before them. A tempo the page
    numbered is left as it is.
    """
    resolved = 0
    time = score.default_time
    first: DirectionSpec | None = None
    last: DirectionSpec | None = None
    grid = score.measure_grid()
    for index, column in enumerate(grid):
        if column.time is not None:
            time = column.time
        unit, dots = beat_of(time.beats, time.beat_type)
        for part in score.parts:
            if index >= len(part.measures):
                continue
            measure = part.measures[index]
            tempo_at = {Fraction(d.offset) for d in measure.directions if d.kind == "tempo"}
            order = sorted(range(len(measure.directions)),
                           key=lambda i: Fraction(measure.directions[i].offset))
            for position in order:
                direction = measure.directions[position]
                if (direction.kind == "words" and Fraction(direction.offset) not in tempo_at
                        and names_a_tempo(direction.value)):
                    direction = DirectionSpec.model_validate(
                        {**direction.model_dump(), "kind": "tempo"})
                    measure.directions[position] = direction
                    tempo_at.add(Fraction(direction.offset))
                    resolved += 1
                if direction.kind != "tempo":
                    continue
                back = returns_to(direction.value)
                if direction.bpm is None and back:
                    source = first if back == "first" else last
                    if source is not None and source.bpm is not None:
                        direction.bpm = source.bpm
                        direction.beat_unit = source.beat_unit
                        direction.beat_unit_dots = source.beat_unit_dots
                        direction.bpm_from = "term"
                        if direction.show_metronome is None:
                            direction.show_metronome = False
                        resolved += 1
                elif direction.bpm_from == "term" and not back and (
                        direction.beat_unit, direction.beat_unit_dots) != (unit, dots):
                    direction.beat_unit, direction.beat_unit_dots = unit, dots
                    resolved += 1
                if direction.bpm is not None:
                    first = first or direction
                    last = direction
    return resolved


def normalize_score(score: ScoreSpec) -> ScoreSpec:
    """Resolve every derived value in place and return the score."""
    resolve_instrument_changes(score)
    resolve_percussion_events(score)
    resolve_tuplet_presentation(score)
    resolve_tempo_words(score)
    return score


__all__ = [
    "normalize_score",
    "resolve_instrument_changes",
    "resolve_percussion_events",
    "resolve_tempo_words",
    "resolve_tuplet_presentation",
]
