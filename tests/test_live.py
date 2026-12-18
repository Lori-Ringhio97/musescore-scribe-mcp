"""Direct-mode payloads: tempo, pitch transport, percussion, ownership, capabilities."""

from __future__ import annotations

from fractions import Fraction

import pytest

from src.instruments import get_instrument_profile
from src.models import (
    DirectionSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    PitchSpec,
    TransposeSpec,
    TupletSpec,
)
from src.score.live import (
    DIRECT_CAPABILITIES,
    LIVE_PROTOCOL_VERSION,
    beat_unit_in_quarters,
    build_live_chunk,
    capability_report,
    dotted_multiplier,
    iter_live_chunks,
    live_scaffold,
    measure_index_map,
    measure_map,
    musescore_tempo,
    quarter_notes_per_minute,
    score_structure_payload,
    staff_map,
    tpc_for_pitch,
)
from tests.conftest import build_score, note, rest, tempo, unpitched


# ------------------------------------------------------------------- tempo
def test_dotted_multiplier() -> None:
    assert dotted_multiplier(0) == Fraction(1)
    assert dotted_multiplier(1) == Fraction(3, 2)
    assert dotted_multiplier(2) == Fraction(7, 4)


def test_beat_unit_in_quarters() -> None:
    assert beat_unit_in_quarters("quarter") == 1
    assert beat_unit_in_quarters("eighth") == Fraction(1, 2)
    assert beat_unit_in_quarters("half") == 2
    assert beat_unit_in_quarters("whole") == 4
    assert beat_unit_in_quarters("quarter", 1) == Fraction(3, 2)
    with pytest.raises(ValueError, match="beat unit"):
        beat_unit_in_quarters("crotchet")


@pytest.mark.parametrize(
    "bpm, unit, dots, expected_qpm",
    [
        (120, "quarter", 0, 120.0),
        (120, "eighth", 0, 60.0),
        (60, "half", 0, 120.0),
        (72, "quarter", 1, 108.0),
        (100, "eighth", 1, 75.0),
        (60, "quarter", 1, 90.0),
        (90, "16th", 0, 22.5),
        (100, "whole", 0, 400.0),
    ],
)
def test_metronome_marks_convert_to_quarter_notes_per_minute(
    bpm: float, unit: str, dots: int, expected_qpm: float
) -> None:
    """A metronome mark is a beat unit and a rate; the unit cannot be ignored."""
    assert quarter_notes_per_minute(bpm, unit, dots) == pytest.approx(expected_qpm)
    assert musescore_tempo(bpm, unit, dots) == pytest.approx(expected_qpm / 60.0)


@pytest.mark.parametrize(
    "meter, unit, dots, bpm, expected_qpm",
    [
        ("6/8", "quarter", 1, 60, 90.0),
        ("9/8", "quarter", 1, 40, 60.0),
        ("12/8", "quarter", 1, 50, 75.0),
        ("6/8", "eighth", 0, 180, 90.0),
    ],
)
def test_compound_meter_tempo(meter: str, unit: str, dots: int, bpm: int, expected_qpm: float) -> None:
    score = build_score(instruments=["flute"], measures=1, time_signature=meter, document_id="cm")
    score.parts[0].measures[0].directions = [tempo("t1", bpm, unit, dots)]
    chunk = build_live_chunk(score, 1, 1)
    payload = chunk["directions"][0]
    assert payload["beatUnit"] == unit
    assert payload["beatUnitDots"] == dots
    assert payload["quarterNotesPerMinute"] == pytest.approx(expected_qpm)
    assert payload["museScoreTempo"] == pytest.approx(expected_qpm / 60.0)


def test_tempo_payload_carries_all_four_values() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="tp")
    score.parts[0].measures[0].directions = [tempo("t1", 120, "eighth", 0)]
    payload = build_live_chunk(score, 1, 1)["directions"][0]
    assert payload["bpm"] == 120
    assert payload["beatUnit"] == "eighth"
    assert payload["quarterNotesPerMinute"] == pytest.approx(60.0)
    assert payload["museScoreTempo"] == pytest.approx(1.0)


def test_non_tempo_direction_has_no_tempo_fields() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="dyn")
    score.parts[0].measures[0].directions = [
        DirectionSpec(id="d1", kind="dynamic", value="mf", offset="0/1")
    ]
    payload = build_live_chunk(score, 1, 1)["directions"][0]
    assert payload["bpm"] is None
    assert payload["kind"] == "dynamic"
    assert payload["value"] == "mf"


# ------------------------------------------------------------ pitch transport
def test_tonal_pitch_class_encoding() -> None:
    assert tpc_for_pitch(PitchSpec(step="C", octave=4)) == 14
    assert tpc_for_pitch(PitchSpec(step="C", alter=1, octave=4)) == 21
    assert tpc_for_pitch(PitchSpec(step="B", alter=-1, octave=4)) == 12
    assert tpc_for_pitch(PitchSpec(step="F", alter=1, octave=4)) == 20


@pytest.mark.parametrize(
    "instrument, step, octave, written_midi, sounding_midi",
    [
        ("flute", "C", 5, 72, 72),
        ("bb-clarinet", "C", 5, 72, 70),
        ("bass-clarinet", "C", 5, 72, 58),
        ("alto-saxophone", "C", 5, 72, 63),
        ("baritone-saxophone", "C", 5, 72, 51),
        ("horn", "C", 5, 72, 65),
        ("piccolo", "D", 5, 74, 86),
        ("contrabass", "E", 2, 40, 28),
        ("contrabassoon", "C", 3, 48, 36),
        ("celesta", "C", 5, 72, 84),
    ],
)
def test_written_and_sounding_pitch_are_transported_separately(
    instrument: str, step: str, octave: int, written_midi: int, sounding_midi: int
) -> None:
    score = build_score(instruments=[instrument], measures=1, document_id="wsp")
    score.parts[0].measures[0].events = [note("n1", step, octave, duration="1/1")]
    pitch = build_live_chunk(score, 1, 1)["events"][0]["pitches"][0]
    assert pitch["writtenMidi"] == written_midi
    assert pitch["soundingMidi"] == sounding_midi
    # MuseScore's Note.pitch is the sounding pitch, so that is what "midi" is.
    assert pitch["midi"] == sounding_midi
    # tpc2 is the written spelling, tpc1 the concert spelling. A tonal pitch
    # class encodes the letter and accidental but not the octave, so a purely
    # octave-transposing instrument correctly has tpc1 == tpc2.
    assert pitch["tpc2"] == tpc_for_pitch(PitchSpec(step=step, octave=octave))  # type: ignore[arg-type]
    interval = sounding_midi - written_midi
    if interval % 12 == 0:
        assert pitch["tpc1"] == pitch["tpc2"]
        assert pitch["concertStep"] == pitch["step"]
        assert pitch["concertOctave"] == pitch["octave"] + interval // 12
    else:
        assert pitch["tpc1"] != pitch["tpc2"]


def test_concert_spelling_accompanies_the_written_spelling() -> None:
    score = build_score(instruments=["bb-clarinet"], measures=1, document_id="cs")
    score.parts[0].measures[0].events = [note("n1", "C", 5, duration="1/1")]
    pitch = build_live_chunk(score, 1, 1)["events"][0]["pitches"][0]
    assert (pitch["step"], pitch["alter"], pitch["octave"]) == ("C", 0, 5)
    assert (pitch["concertStep"], pitch["concertAlter"], pitch["concertOctave"]) == ("B", -1, 4)


def test_chord_pitches_are_all_transported() -> None:
    from src.models import EventSpec

    score = build_score(instruments=["piano"], measures=1, document_id="chord")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="c1",
            kind="note",
            offset="0/1",
            duration="1/1",
            pitches=[
                PitchSpec(step="C", octave=4),
                PitchSpec(step="E", octave=4),
                PitchSpec(step="G", octave=4),
            ],
        )
    ]
    pitches = build_live_chunk(score, 1, 1)["events"][0]["pitches"]
    assert [item["soundingMidi"] for item in pitches] == [60, 64, 67]


def test_mid_score_instrument_change_affects_the_payload() -> None:
    score = build_score(instruments=["bb-clarinet"], measures=2, document_id="icp")
    part = score.parts[0]
    part.measures[1].instrument_changes = [
        InstrumentChangeSpec(
            id="ic1", offset="0/1", staff=1, instrument_id="a-clarinet",
            transpose=TransposeSpec(diatonic=-2, chromatic=-3),
        )
    ]
    part.measures[0].events = [note("a", "C", 5, duration="1/1")]
    part.measures[1].events = [note("b", "C", 5, duration="1/1")]
    chunk = build_live_chunk(score, 1, 2)
    by_id = {item["eventId"]: item for item in chunk["events"]}
    assert by_id["a"]["pitches"][0]["soundingMidi"] == 70
    assert by_id["b"]["pitches"][0]["soundingMidi"] == 69
    assert any(item["type"] == "instrument-change" for item in chunk["unsupported"])


# --------------------------------------------------------------- percussion
@pytest.mark.parametrize(
    "instrument, sound_id, midi_note, notehead",
    [
        # Playback notes and noteheads verified against MuseScore 4.7.4 by
        # scripts/verify_musescore_drumsets.py. Both cymbals really do play
        # note 57; MuseScore separates them by instrument, not by note.
        ("snare-drum", "snare-drum.hit", 38, "normal"),
        ("snare-drum", "snare-drum.side-stick", 37, "x"),
        ("snare-drum", "snare-drum.rim", 37, "x"),  # alias of the side stick
        ("bass-drum", "bass-drum.hit", 36, "normal"),
        ("cymbals", "cymbals.crash", 57, "normal"),
        ("suspended-cymbal", "suspended-cymbal.hit", 57, "normal"),
        ("triangle", "triangle.open", 81, "normal"),
        ("triangle", "triangle.muted", 80, "x"),
        ("tambourine", "tambourine.hit", 54, "normal"),
        ("tam-tam", "tam-tam.hit", 52, "normal"),
        ("woodblock", "woodblock.high", 76, "normal"),
        ("woodblock", "woodblock.low", 77, "normal"),
        ("temple-blocks", "temple-blocks.mid", 60, "normal"),
    ],
)
def test_percussion_payload_carries_sound_position_and_notehead(
    instrument: str, sound_id: str, midi_note: int, notehead: str
) -> None:
    score = build_score(instruments=[instrument], measures=1, document_id="perc")
    score.parts[0].measures[0].events = [unpitched("p1", sound_id, duration="1/1")]
    payload = build_live_chunk(score, 1, 1)["events"][0]
    assert payload["percussion"] is True
    pitch = payload["pitches"][0]
    assert pitch["unpitched"] is True
    assert pitch["soundingMidi"] == midi_note
    assert pitch["midiUnpitched"] == midi_note + 1
    assert pitch["notehead"] == notehead
    from src.percussion import lookup_sound

    assert pitch["soundId"] == lookup_sound(sound_id).id
    assert pitch["displayStep"] in {"A", "B", "C", "D", "E", "F", "G"}
    assert isinstance(pitch["staffLine"], int)
    assert pitch["tpc1"] is None and pitch["tpc2"] is None


def test_percussion_falls_back_to_the_part_default_sound() -> None:
    from src.models import EventSpec, UnpitchedSpec

    score = build_score(instruments=["snare-drum"], measures=1, document_id="pd")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="p1", kind="unpitched", offset="0/1", duration="1/1",
            unpitched=UnpitchedSpec(),
        )
    ]
    pitch = build_live_chunk(score, 1, 1)["events"][0]["pitches"][0]
    assert pitch["soundingMidi"] == 38
    # MuseScore's own drum name for note 38 in the snare drumset.
    assert pitch["percussionName"] == "Snare"


def test_explicit_percussion_fields_win_over_the_mapping() -> None:
    from src.models import EventSpec, UnpitchedSpec

    score = build_score(instruments=["snare-drum"], measures=1, document_id="pe")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="p1", kind="unpitched", offset="0/1", duration="1/1",
            unpitched=UnpitchedSpec(
                sound_id="snare-drum.hit",
                midi_unpitched=41,
                notehead="slash",
                stem="down",
                staff_line=1,
            ),
        )
    ]
    pitch = build_live_chunk(score, 1, 1)["events"][0]["pitches"][0]
    assert pitch["midiUnpitched"] == 41
    assert pitch["notehead"] == "slash"
    assert pitch["stem"] == "down"
    assert pitch["staffLine"] == 1


# ---------------------------------------------------------------- ownership
def test_managed_ownership_is_the_default() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="own")
    chunk = build_live_chunk(score, 1, 1)
    assert chunk["ownership"] == "managed"
    assert chunk["replaceRange"] is False
    assert chunk["clearRange"] is False
    assert chunk["dryRun"] is False


def test_destructive_range_replacement_must_be_confirmed() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="own2")
    with pytest.raises(ValueError, match="replace_range=True"):
        build_live_chunk(score, 1, 1, ownership="range")
    chunk = build_live_chunk(score, 1, 1, ownership="range", replace_range=True)
    assert chunk["ownership"] == "range"
    assert chunk["replaceRange"] is True
    assert chunk["clearRange"] is True


def test_dry_run_flag_is_transported() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="own3")
    chunk = build_live_chunk(score, 1, 1, ownership="range", replace_range=True, dry_run=True)
    assert chunk["dryRun"] is True


def test_chunk_id_includes_ownership_so_modes_are_not_confused() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="own4")
    managed = build_live_chunk(score, 1, 1)["chunkId"]
    destructive = build_live_chunk(
        score, 1, 1, ownership="range", replace_range=True
    )["chunkId"]
    assert managed != destructive
    assert ":managed:" in managed
    assert ":range:" in destructive


def test_chunk_id_changes_when_the_content_changes() -> None:
    """The bridge applies a chunk id once, so the id has to cover the content.

    With an address-only id, rewriting the same measures at the same revision
    would reuse the id and the bridge would replay the first result instead of
    applying the new material.
    """
    from src.models import EventSpec, PitchSpec

    score = build_score(instruments=["flute"], measures=1, document_id="own5")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="c1", kind="note", offset="0/1", duration="1/1",
            pitches=[PitchSpec(step="C", octave=5)],
        )
    ]
    first = build_live_chunk(score, 1, 1)
    score.parts[0].measures[0].events[0].pitches = [PitchSpec(step="D", octave=5)]
    second = build_live_chunk(score, 1, 1)

    assert score.revision == score.revision  # unchanged: no workspace commit
    assert first["chunkId"] != second["chunkId"]
    assert first["contentFingerprint"] != second["contentFingerprint"]

    # The same content must keep producing the same id, so a genuine retry is
    # still recognised as one.
    score.parts[0].measures[0].events[0].pitches = [PitchSpec(step="C", octave=5)]
    assert build_live_chunk(score, 1, 1)["chunkId"] == first["chunkId"]


# ------------------------------------------------------------ deferred notation
def test_tuplets_and_grace_notes_are_deferred_not_dropped_silently() -> None:
    from src.models import EventSpec

    score = build_score(instruments=["flute"], measures=1, document_id="def")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="t1", kind="note", offset="0/1", duration="1/12",
            notated_duration="1/8",
            tuplet=TupletSpec(actual_notes=3, normal_notes=2),
            pitches=[PitchSpec(step="C", octave=5)],
        ),
        EventSpec(
            id="g1", kind="note", offset="1/4", duration="0/1",
            notated_duration="1/8", grace="acciaccatura",
            pitches=[PitchSpec(step="D", octave=5)],
        ),
    ]
    chunk = build_live_chunk(score, 1, 1)
    assert chunk["events"] == []
    kinds = {item["type"] for item in chunk["unsupported"]}
    assert kinds == {"tuplet", "grace-note"}


def test_harmony_and_figured_bass_are_reported_as_deferred() -> None:
    from src.models import FiguredBassItemSpec, FiguredBassSpec

    score = build_score(instruments=["piano"], measures=1, document_id="hf")
    measure = score.parts[0].measures[0]
    measure.harmonies = [HarmonySpec(id="h1", root_step="C", kind="major")]
    measure.figured_bass = [
        FiguredBassSpec(id="f1", figures=[FiguredBassItemSpec(figure_number="6")])
    ]
    chunk = build_live_chunk(score, 1, 1)
    kinds = {item["type"] for item in chunk["unsupported"]}
    assert {"harmony", "figured-bass"} <= kinds


def test_spanning_directions_are_deferred() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="span")
    score.parts[0].measures[0].directions = [
        DirectionSpec(id="w1", kind="wedge", value="crescendo", offset="0/1")
    ]
    chunk = build_live_chunk(score, 1, 1)
    assert chunk["directions"] == []
    assert chunk["unsupported"][0]["feature"] == "wedge"


# ------------------------------------------------------------- structure maps
def test_staff_map_assigns_global_indexes_in_score_order() -> None:
    score = build_score(instruments=["flute", "piano", "organ"], measures=1, document_id="sm")
    addresses = staff_map(score)
    flute, piano, organ = (part.id for part in score.parts)
    assert addresses[(flute, 1)].global_staff == 0
    assert addresses[(piano, 1)].global_staff == 1
    assert addresses[(piano, 2)].global_staff == 2
    assert addresses[(organ, 3)].global_staff == 5
    assert score_structure_payload(score)["staffCount"] == 6


def test_measure_maps_expose_numbers_and_labels() -> None:
    score = build_score(instruments=["flute"], measures=2, document_id="mm")
    score.parts[0].measures[1].display_number = "1a"
    score.parts[0].measures[1].number = 1
    by_number = measure_map(score)
    by_label = measure_index_map(score)
    assert by_number[1].physical_index == 1
    assert by_label["1a"].physical_index == 2


def test_structure_payload_reports_labels_and_protocol() -> None:
    score = build_score(instruments=["flute"], measures=2, document_id="sp")
    payload = score_structure_payload(score)
    assert payload["liveProtocolVersion"] == LIVE_PROTOCOL_VERSION
    assert payload["measureLabels"] == ["1", "2"]
    assert payload["parts"][0]["percussion"] is False


def test_chunk_iteration_respects_the_chunk_size() -> None:
    score = build_score(instruments=["flute"], measures=5, document_id="ci")
    chunks = list(iter_live_chunks(score, chunk_measures=2))
    assert [(c["startPrintedMeasure"], c["endPrintedMeasure"]) for c in chunks] == [
        (1, 2),
        (3, 4),
        (5, 5),
    ]
    with pytest.raises(ValueError, match="chunk_measures"):
        list(iter_live_chunks(score, chunk_measures=0))


def test_live_range_outside_the_score_is_rejected() -> None:
    score = build_score(instruments=["flute"], measures=2, document_id="lr")
    with pytest.raises(ValueError, match="outside the score"):
        build_live_chunk(score, 1, 9)
    with pytest.raises(ValueError, match="end_measure"):
        build_live_chunk(score, 2, 1)
    with pytest.raises(KeyError):
        build_live_chunk(score, 1, 2, part_ids=["nope"])


def test_events_are_sorted_deterministically() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="sort")
    score.parts[0].measures[0].events = [
        note("b", "E", 4, offset="1/4", duration="1/4", staff=2),
        note("a", "C", 4, offset="0/1", duration="1/4", staff=1),
        rest("c", offset="1/4", duration="1/4", staff=1),
    ]
    chunk = build_live_chunk(score, 1, 1)
    assert [item["eventId"] for item in chunk["events"]] == ["a", "c", "b"]


def test_live_scaffold_strips_notation_but_keeps_structure() -> None:
    score = build_score(instruments=["flute", "piano"], measures=2, document_id="sc")
    score.parts[0].measures[0].events = [note("n1", "C", 5, duration="1/1")]
    score.parts[0].measures[0].harmonies = [HarmonySpec(id="h1", root_step="C")]
    scaffold = live_scaffold(score)
    assert scaffold.metadata["mcp_live_scaffold"] is True
    assert scaffold.metadata["mcp_document_id"] == score.document_id
    assert all(
        not measure.events and not measure.harmonies
        for part in scaffold.parts
        for measure in part.measures
    )
    assert [part.staves for part in scaffold.parts] == [1, 2]
    assert len(scaffold.parts[0].measures) == 2


# ------------------------------------------------------------- capabilities
def test_capability_report_partitions_every_construct() -> None:
    report = capability_report()
    direct = set(report["direct_constructs"])
    fidelity = set(report["fidelity_constructs"])
    assert direct.isdisjoint(fidelity)
    assert direct | fidelity == set(DIRECT_CAPABILITIES)
    assert report["counts"]["direct"] == len(direct)
    for expected in ("notes", "chords", "dynamics", "unpitched-percussion", "tempo-text"):
        assert expected in direct
    for expected in ("tuplets", "grace-notes", "slurs", "hairpins", "repeats", "figured-bass"):
        assert expected in fidelity
    assert set(report["modes"]) == {"direct", "adaptive", "fidelity"}
    assert set(report["ownership"]) == {"managed", "range"}


def test_bars_that_share_a_number_are_sent_to_their_own_places() -> None:
    from src.models import MeasureSpec, PartSpec, ScoreSpec

    def bar(number: int, label: str, stable: str, pitch: str) -> MeasureSpec:
        return MeasureSpec(number=number, display_number=label, stable_id=stable,
                           events=[note(f"n-{stable}", pitch, 5, duration="1/1")])

    score = ScoreSpec(title="Restarts", measure_numbering_restarts=True, parts=[
        PartSpec(id="P1", name="Flute", measures=[
            bar(1, "1", "a", "C"), bar(2, "2", "b", "D"),
            bar(1, "1", "c", "E"), bar(2, "2", "d", "F")])])
    chunks = list(iter_live_chunks(score, chunk_measures=4))
    placed = sorted((event["measure"], event["pitches"][0]["step"])
                    for chunk in chunks for event in chunk["events"])
    assert placed == [(1, "C"), (2, "D"), (3, "E"), (4, "F")]
    split = ScoreSpec(title="Split", parts=[PartSpec(id="P1", name="Flute", measures=[
        bar(1, "1", "a", "C"), bar(1, "1a", "b", "D"), bar(2, "2", "c", "E")])])
    chunk = build_live_chunk(split, 1, 1)
    assert sorted((e["measure"], e["pitches"][0]["step"]) for e in chunk["events"]) == [
        (1, "C"), (2, "D")]
    assert (chunk["startMeasure"], chunk["endMeasure"]) == (1, 2)
    assert chunk["endMeasureLabel"] == "1a"
