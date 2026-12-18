"""Synthetic orchestral fixtures used by round-trip and GUI tests.

Everything here is generated. There is no transcription of any real work, no
score-specific data, and no user material: the fixtures exist to exercise the
notation the canonical schema claims to support, across the instrument families
a full score contains.
"""

from __future__ import annotations

from typing import Any

from ..instruments import PartTemplate
from ..models import (
    BarlineSpec,
    BeamSpec,
    ClefSpec,
    DirectionSpec,
    EndingSpec,
    EventSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    KeySignatureSpec,
    PartGroupSpec,
    PitchSpec,
    RepeatSpec,
    ScoreSpec,
    SpannerMark,
    TimeSignatureSpec,
    TupletSpec,
    UnpitchedSpec,
    normalize_measure_identity,
)
from .initializer import build_initialized_score, written_key
from .normalize import normalize_score

#: One representative instrument per family a full score contains, including
#: transposing, octave-transposing, multi-staff, pitched-percussion, and
#: unpitched-percussion parts.
ORCHESTRAL_LAYOUT: tuple[str, ...] = (
    "piccolo",
    "flute",
    "oboe",
    "bb-clarinet",
    "bass-clarinet",
    "bassoon",
    "contrabassoon",
    "horn",
    "bb-trumpet",
    "trombone",
    "tuba",
    "timpani",
    "glockenspiel",
    "snare-drum",
    "bass-drum",
    "cymbals",
    "harp",
    "piano",
    "violin",
    "viola",
    "violoncello",
    "contrabass",
)


def _note(
    event_id: str,
    step: str,
    octave: int,
    *,
    offset: str,
    duration: str,
    alter: int = 0,
    voice: int = 1,
    staff: int = 1,
    **extra: Any,
) -> EventSpec:
    return EventSpec(
        id=event_id,
        kind="note",
        offset=offset,
        duration=duration,
        voice=voice,
        staff=staff,
        pitches=[PitchSpec(step=step, alter=alter, octave=octave)],  # type: ignore[arg-type]
        **extra,
    )


def _rest(event_id: str, *, offset: str, duration: str, voice: int = 1, staff: int = 1, **extra):
    return EventSpec(
        id=event_id,
        kind="rest",
        offset=offset,
        duration=duration,
        voice=voice,
        staff=staff,
        **extra,
    )


def _fill(part, *, staves: int = 1, default_time: TimeSignatureSpec | None = None) -> None:
    """Give every empty measure an explicit rest that matches its own meter."""
    current = default_time or TimeSignatureSpec()
    for measure in part.measures:
        if measure.time is not None:
            current = measure.time
        duration = (
            measure.actual_duration
            if measure.actual_duration is not None
            else str(current.duration())
        )
        # Fill every staff that has no content, not only a wholly empty measure:
        # a two-staff part with material on one staff still needs a rest on the
        # other one.
        occupied = {event.staff for event in measure.events}
        for staff in range(1, staves + 1):
            if staff in occupied:
                continue
            measure.events.append(
                _rest(
                    f"{part.id}-m{measure.number}-s{staff}",
                    offset="0/1",
                    duration=duration,
                    staff=staff,
                )
            )


def orchestral_fixture(*, measures: int = 8, document_id: str = "fixture-orchestral") -> ScoreSpec:
    """A generic orchestral score covering every supported family.

    Measure plan:

    1. Tempo, dynamics, rehearsal mark, plain notes and a chord.
    2. Two voices on one staff, a tie and a slur, articulations.
    3. A triplet and a grace note.
    4. Key and meter change, a clef change.
    5. Unpitched percussion with distinct techniques.
    6. Chord symbols and a mid-score instrument change.
    7. A repeat with a first ending.
    8. A system break, and the harp on both of its staves.
    """
    score = build_initialized_score(
        title="Generic orchestral fixture",
        composer="MuseScore Scribe MCP test suite",
        measures=measures,
        document_id=document_id,
        time_signature="4/4",
        parts=[PartTemplate(instrument=name) for name in ORCHESTRAL_LAYOUT],
    )
    # Grouping: woodwinds, brass and strings; percussion, harp and piano
    # stay outside any bracket.
    score.part_groups = [
        PartGroupSpec(
            id="grp-ww",
            name="Woodwinds",
            abbreviation="Ww.",
            symbol="bracket",
            group_barline="yes",
            part_ids=[part.id for part in score.parts[:7]],
        ),
        PartGroupSpec(
            id="grp-br",
            name="Brass",
            abbreviation="Br.",
            symbol="bracket",
            part_ids=[part.id for part in score.parts[7:11]],
        ),
        PartGroupSpec(
            id="grp-str",
            name="Strings",
            abbreviation="Str.",
            symbol="bracket",
            part_ids=[part.id for part in score.parts[18:22]],
        ),
    ]

    flute = score.parts[1]
    clarinet = score.parts[3]
    horn = score.parts[7]
    timpani = score.parts[11]
    snare = score.parts[13]
    bass_drum = score.parts[14]
    cymbals = score.parts[15]
    harp = score.parts[16]
    piano = score.parts[17]
    violin = score.parts[18]
    cello = score.parts[20]

    # --- measure 1: tempo, dynamics, rehearsal mark, notes and a chord ----
    flute.measures[0].directions = [
        DirectionSpec(
            id="d-tempo", kind="tempo", offset="0/1", bpm=96, beat_unit="quarter",
            placement="above",
        ),
        DirectionSpec(id="d-reh", kind="rehearsal", offset="0/1", value="A"),
        DirectionSpec(id="d-dyn", kind="dynamic", offset="0/1", value="mf", placement="below"),
        DirectionSpec(
            id="d-words", kind="words", offset="1/2", value="espressivo", font_style="italic"
        ),
    ]
    flute.measures[0].events = [
        _note("fl-1", "G", 5, offset="0/1", duration="1/4"),
        _note("fl-2", "A", 5, offset="1/4", duration="1/4"),
        _note("fl-3", "B", 5, offset="1/2", duration="1/4"),
        _note("fl-4", "C", 6, offset="3/4", duration="1/4"),
    ]
    violin.measures[0].events = [
        EventSpec(
            id="vln-chord",
            kind="note",
            offset="0/1",
            duration="1/2",
            pitches=[
                PitchSpec(step="G", octave=4),
                PitchSpec(step="B", octave=4),
                PitchSpec(step="D", octave=5),
            ],
        ),
        _rest("vln-r1", offset="1/2", duration="1/2"),
    ]

    # --- measure 2: two voices, tie, slur, articulations -----------------
    violin.measures[1].events = [
        _note(
            "vln-v1-a", "E", 5, offset="0/1", duration="1/2", voice=1,
            slurs=[SpannerMark(type="start")], articulations=["accent"],
            beams=[BeamSpec(number=1, value="begin")],
        ),
        _note(
            "vln-v1-b", "F", 5, offset="1/2", duration="1/2", voice=1,
            slurs=[SpannerMark(type="stop")], articulations=["tenuto"],
            beams=[BeamSpec(number=1, value="end")],
        ),
        _note("vln-v2-a", "G", 4, offset="0/1", duration="1/1", voice=2, ties=["start"]),
    ]
    violin.measures[2].events = [
        _note("vln-v2-b", "G", 4, offset="0/1", duration="1/1", voice=2, ties=["stop"]),
        _note(
            "vln-trip-1", "A", 5, offset="0/1", duration="1/12", voice=1,
            notated_duration="1/8",
            tuplet=TupletSpec(actual_notes=3, normal_notes=2, bracket=True, show_number="actual"),
            tuplet_marks=[SpannerMark(type="start")],
        ),
        _note(
            "vln-trip-2", "B", 5, offset="1/12", duration="1/12", voice=1,
            notated_duration="1/8",
            tuplet=TupletSpec(actual_notes=3, normal_notes=2),
        ),
        _note(
            "vln-trip-3", "C", 6, offset="1/6", duration="1/12", voice=1,
            notated_duration="1/8",
            tuplet=TupletSpec(actual_notes=3, normal_notes=2),
            tuplet_marks=[SpannerMark(type="stop")],
        ),
        _rest("vln-r2", offset="1/4", duration="3/4", voice=1, notated_duration="1/2", dots=1),
    ]

    # --- measure 3: grace note and ornaments on the clarinet -------------
    clarinet.measures[2].events = [
        EventSpec(
            id="cl-grace",
            kind="note",
            offset="0/1",
            duration="0/1",
            notated_duration="1/8",
            grace="acciaccatura",
            pitches=[PitchSpec(step="D", octave=5)],
        ),
        _note(
            "cl-main", "E", 5, offset="0/1", duration="1/2",
            ornaments=["trill-mark"], fermata="normal",
        ),
        _rest("cl-r", offset="1/2", duration="1/2"),
    ]

    # --- measure 4: key, meter, and clef change on the cello -------------
    for part in score.parts:
        # D major as it sounds: each transposing part prints its own key
        concert = KeySignatureSpec(fifths=2, mode="major")
        part.measures[3].key = (written_key(concert, part.transpose)
                                if part.transpose and not part.percussion else concert)
        part.measures[3].time = TimeSignatureSpec(beats="3", beat_type=4)
    cello.measures[3].clefs = [ClefSpec(sign="C", line=4, staff=1)]
    cello.measures[3].events = [
        _note("vc-1", "A", 3, offset="0/1", duration="1/4"),
        _note("vc-2", "B", 3, offset="1/4", duration="1/4"),
        _note("vc-3", "C", 4, alter=1, offset="1/2", duration="1/4", accidental="sharp"),
    ]

    # --- measure 5: unpitched percussion --------------------------------
    for part in score.parts:
        part.measures[4].time = TimeSignatureSpec(beats="4", beat_type=4)
    snare.measures[4].events = [
        EventSpec(
            id="sn-1", kind="unpitched", offset="0/1", duration="1/4",
            unpitched=UnpitchedSpec(sound_id="snare-drum.hit"),
        ),
        EventSpec(
            id="sn-2", kind="unpitched", offset="1/4", duration="1/4",
            unpitched=UnpitchedSpec(sound_id="snare-drum.rim"),
        ),
        _rest("sn-r", offset="1/2", duration="1/2"),
    ]
    bass_drum.measures[4].events = [
        EventSpec(
            id="bd-1", kind="unpitched", offset="0/1", duration="1/2",
            unpitched=UnpitchedSpec(sound_id="bass-drum.hit"),
        ),
        _rest("bd-r", offset="1/2", duration="1/2"),
    ]
    cymbals.measures[4].events = [
        EventSpec(
            id="cym-1", kind="unpitched", offset="0/1", duration="1/1",
            unpitched=UnpitchedSpec(sound_id="cymbals.crash"),
        )
    ]
    timpani.measures[4].events = [
        _note("timp-1", "G", 2, offset="0/1", duration="1/2"),
        _note("timp-2", "D", 3, offset="1/2", duration="1/2"),
    ]

    # --- measure 6: chord symbols and an instrument change --------------
    piano.measures[5].harmonies = [
        HarmonySpec(id="h1", offset="0/1", root_step="D", kind="major", staff=1),
        HarmonySpec(id="h2", offset="1/2", root_step="A", kind="dominant", kind_text="7", staff=1),
    ]
    piano.measures[5].events = [
        _note("pn-r-1", "D", 4, offset="0/1", duration="1/2", staff=1),
        _note("pn-r-2", "A", 4, offset="1/2", duration="1/2", staff=1),
        _note("pn-l-1", "D", 2, offset="0/1", duration="1/1", staff=2),
    ]
    flute.measures[5].instrument_changes = [
        InstrumentChangeSpec(
            id="ic-1",
            offset="0/1",
            staff=1,
            instrument_id="piccolo",
            instrument_name="Piccolo",
            instrument_sound="wind.flutes.flute.piccolo",
        )
    ]

    # --- measure 7: repeat with a first ending --------------------------
    for part in score.parts:
        part.measures[6].barlines = [
            BarlineSpec(
                location="left",
                repeat=RepeatSpec(direction="forward"),
                ending=EndingSpec(number="1", type="start"),
            ),
            BarlineSpec(
                location="right",
                style="light-heavy",
                repeat=RepeatSpec(direction="backward", times=2),
                ending=EndingSpec(number="1", type="stop"),
            ),
        ]
    horn.measures[6].events = [
        _note("hn-1", "C", 5, offset="0/1", duration="1/2"),
        _rest("hn-r", offset="1/2", duration="1/2"),
    ]

    # --- measure 8: a system break, the harp on both staves ------------
    for part in score.parts:
        part.measures[7].print_new_system = True
    harp.measures[7].events = [
        _note("hp-1", "C", 4, offset="0/1", duration="1/2", staff=1),
        _note("hp-2", "C", 3, offset="0/1", duration="1/2", staff=2),
        _rest("hp-r1", offset="1/2", duration="1/2", staff=1),
        _rest("hp-r2", offset="1/2", duration="1/2", staff=2),
    ]

    for part in score.parts:
        _fill(part, staves=part.staves, default_time=score.default_time)
    return normalize_measure_identity(normalize_score(score))


def transposing_fixture(*, document_id: str = "fixture-transposing") -> ScoreSpec:
    """One written middle C per transposing instrument.

    Every part is given the same written pitch, so the sounding pitches after a
    round trip are a direct check of the transposition transport.
    """
    layout = (
        "flute",
        "piccolo",
        "bb-clarinet",
        "a-clarinet",
        "bass-clarinet",
        "eb-clarinet",
        "alto-saxophone",
        "baritone-saxophone",
        "horn",
        "bb-trumpet",
        "english-horn",
        "contrabassoon",
        "contrabass",
        "celesta",
        "glockenspiel",
        "xylophone",
        "classical-guitar",
        "tenor-voice",
    )
    score = build_initialized_score(
        title="Generic transposition fixture",
        measures=2,
        document_id=document_id,
        parts=[PartTemplate(instrument=name) for name in layout],
    )
    for part in score.parts:
        part.measures[0].events = [
            _note(f"{part.id}-c", "C", 4, offset="0/1", duration="1/2"),
            _note(f"{part.id}-g", "G", 4, offset="1/2", duration="1/2"),
        ]
        _fill(part, staves=part.staves, default_time=score.default_time)
    return normalize_measure_identity(normalize_score(score))


def multi_staff_fixture(*, document_id: str = "fixture-multi-staff") -> ScoreSpec:
    """Piano, harp, and a three-staff organ with material on every staff."""
    score = build_initialized_score(
        title="Generic multi-staff fixture",
        measures=2,
        document_id=document_id,
        parts=[PartTemplate(instrument=name) for name in ("piano", "harp", "organ")],
    )
    pitches = {1: ("C", 5), 2: ("C", 3), 3: ("C", 2)}
    for part in score.parts:
        for staff in range(1, part.staves + 1):
            step, octave = pitches[staff]
            part.measures[0].events.append(
                _note(f"{part.id}-s{staff}", step, octave, offset="0/1", duration="1/1", staff=staff)
            )
        _fill(part, staves=part.staves, default_time=score.default_time)
    return normalize_measure_identity(normalize_score(score))


def percussion_fixture(*, document_id: str = "fixture-percussion") -> ScoreSpec:
    """Every catalog percussion instrument, pitched and unpitched."""
    unpitched = (
        ("snare-drum", "snare-drum.hit"),
        ("bass-drum", "bass-drum.hit"),
        ("cymbals", "cymbals.crash"),
        ("suspended-cymbal", "suspended-cymbal.hit"),
        ("triangle", "triangle.open"),
        ("tambourine", "tambourine.hit"),
        ("tam-tam", "tam-tam.hit"),
        ("woodblock", "woodblock.high"),
    )
    pitched = ("timpani", "glockenspiel", "xylophone", "vibraphone", "marimba", "tubular-bells")
    score = build_initialized_score(
        title="Generic percussion fixture",
        measures=2,
        document_id=document_id,
        parts=[
            PartTemplate(instrument=name)
            for name in tuple(item[0] for item in unpitched) + pitched
        ],
    )
    for part in score.parts:
        catalog_id = part.musescore_instrument_id
        sound_id = None
        for instrument, sound in unpitched:
            if part.instrument_name and part.instrument_name == instrument:
                sound_id = sound
        if part.percussion:
            sound_id = sound_id or f"{catalog_id}.hit"
            part.measures[0].events = [
                EventSpec(
                    id=f"{part.id}-hit",
                    kind="unpitched",
                    offset="0/1",
                    duration="1/2",
                    unpitched=UnpitchedSpec(),
                ),
                _rest(f"{part.id}-r", offset="1/2", duration="1/2"),
            ]
        else:
            part.measures[0].events = [
                _note(f"{part.id}-p", "G", 4, offset="0/1", duration="1/1")
            ]
        _fill(part, staves=part.staves, default_time=score.default_time)
    return normalize_measure_identity(normalize_score(score))


FIXTURES = {
    "orchestral": orchestral_fixture,
    "transposing": transposing_fixture,
    "multi-staff": multi_staff_fixture,
    "percussion": percussion_fixture,
}


__all__ = [
    "FIXTURES",
    "ORCHESTRAL_LAYOUT",
    "multi_staff_fixture",
    "orchestral_fixture",
    "percussion_fixture",
    "transposing_fixture",
]
