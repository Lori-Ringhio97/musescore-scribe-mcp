"""Written vs sounding pitch, instrument replacement, and the range engine."""

from __future__ import annotations

import pytest

from src.instruments import get_instrument_profile
from src.models import (
    ClefSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    KeySignatureSpec,
    MeasureSpec,
    PartSpec,
    PitchSpec,
    ScoreSpec,
    TransposeSpec,
    normalize_measure_identity,
)
from src.score.ranges import TIER_SEVERITY, octave_shift_into
from src.score.transposition import (
    ReplacementInterval,
    active_instrument_state,
    concert_pitch_for,
    evaluate_part_ranges,
    pitch_to_midi,
    replace_part_instrument,
    replacement_interval,
    sounding_midi,
    suggest_octave_passages,
    transpose_harmony,
    transpose_key_signature,
    transpose_pitch,
)
from tests.conftest import build_score, note


def _single_part_score(
    instrument: str,
    events: list,
    *,
    measures: int = 1,
    clefs: list[ClefSpec] | None = None,
) -> ScoreSpec:
    score = build_score(instruments=[instrument], measures=measures, document_id="tp")
    part = score.parts[0]
    if clefs is not None:
        part.default_clefs = clefs
        part.measures[0].clefs = [item.model_copy(deep=True) for item in clefs]
    part.measures[0].events = events
    return score


# ------------------------------------------------------------- pitch algebra
def test_pitch_to_midi_and_sounding_pitch() -> None:
    middle_c = PitchSpec(step="C", octave=4)
    assert pitch_to_midi(middle_c) == 60
    assert sounding_midi(middle_c, None) == 60
    assert sounding_midi(middle_c, TransposeSpec(diatonic=-1, chromatic=-2)) == 58


def test_transpose_pitch_keeps_diatonic_spelling() -> None:
    written = transpose_pitch(PitchSpec(step="C", octave=4), diatonic=1, chromatic=2)
    assert (written.step, written.alter, written.octave) == ("D", 0, 4)
    flat = transpose_pitch(
        PitchSpec(step="C", octave=4), diatonic=-1, chromatic=-2, accidental_policy="flats"
    )
    assert (flat.step, flat.alter, flat.octave) == ("B", -1, 3)


def test_concert_pitch_spelling_is_separate_from_the_written_spelling() -> None:
    written = PitchSpec(step="C", octave=5)
    concert = concert_pitch_for(written, TransposeSpec(diatonic=-1, chromatic=-2))
    assert (concert.step, concert.alter, concert.octave) == ("B", -1, 4)
    assert pitch_to_midi(written) == 72
    assert pitch_to_midi(concert) == 70


@pytest.mark.parametrize(
    "instrument, written_step, written_octave, expected_sounding",
    [
        ("flute", "C", 5, 72),
        ("bb-clarinet", "C", 5, 70),
        ("bass-clarinet", "C", 5, 58),
        ("alto-saxophone", "C", 5, 63),
        ("baritone-saxophone", "C", 5, 51),
        ("horn", "C", 5, 65),
        ("piccolo", "C", 5, 84),
        ("contrabass", "C", 3, 36),
        ("contrabassoon", "C", 3, 36),
        ("celesta", "C", 4, 72),
        ("glockenspiel", "C", 4, 84),
        ("xylophone", "C", 4, 72),
        ("classical-guitar", "E", 3, 52),
        ("tenor-voice", "C", 4, 60),
    ],
)
def test_sounding_pitch_for_transposing_instruments(
    instrument: str, written_step: str, written_octave: int, expected_sounding: int
) -> None:
    profile = get_instrument_profile(instrument)
    written = PitchSpec(step=written_step, octave=written_octave)  # type: ignore[arg-type]
    assert sounding_midi(written, profile.transpose) == expected_sounding


def test_key_signature_transposition() -> None:
    key = KeySignatureSpec(fifths=0, mode="major")
    # Written key for a B-flat instrument sounding in C is two sharps up a tone.
    moved = transpose_key_signature(key, ReplacementInterval(diatonic=1, chromatic=2))
    assert moved.fifths == 2
    back = transpose_key_signature(moved, ReplacementInterval(diatonic=-1, chromatic=-2))
    assert back.fifths == 0


def test_harmony_transposition_preserves_kind() -> None:
    harmony = HarmonySpec(root_step="C", kind="dominant", kind_text="7", bass_step="E")
    moved = transpose_harmony(harmony, ReplacementInterval(diatonic=1, chromatic=2))
    assert moved.root_step == "D"
    assert moved.bass_step == "F"
    assert moved.kind == "dominant"
    assert moved.kind_text == "7"


def test_replacement_interval_directions() -> None:
    bb = TransposeSpec(diatonic=-1, chromatic=-2)
    eb = TransposeSpec(diatonic=-5, chromatic=-9)
    assert replacement_interval(bb, eb, preserve="sounding_pitch").chromatic == 7
    assert replacement_interval(bb, eb, preserve="written_pitch").chromatic == 0


# ------------------------------------------------------- clef preservation
def test_update_clefs_false_preserves_the_existing_clefs() -> None:
    """Regression: instrument replacement must not reset clefs when asked not to.

    A viola part deliberately notated in alto clef keeps that clef; only the
    instrument metadata changes.
    """
    alto = [ClefSpec(sign="C", line=3, staff=1)]
    score = _single_part_score("viola", [note("n1", "C", 4, duration="1/1")], clefs=alto)
    replaced, report = replace_part_instrument(
        score, part_id=score.parts[0].id, target=get_instrument_profile("violin"),
        update_clefs=False,
    )
    part = replaced.parts[0]
    assert [(c.sign, c.line) for c in part.default_clefs] == [("C", 3)]
    assert [(c.sign, c.line) for c in part.measures[0].clefs] == [("C", 3)]
    assert part.musescore_instrument_id == "violin"
    assert report["clefs_updated"] is False


def test_update_clefs_true_applies_the_target_defaults() -> None:
    alto = [ClefSpec(sign="C", line=3, staff=1)]
    score = _single_part_score("viola", [note("n1", "C", 4, duration="1/1")], clefs=alto)
    replaced, report = replace_part_instrument(
        score, part_id=score.parts[0].id, target=get_instrument_profile("violin"),
        update_clefs=True,
    )
    part = replaced.parts[0]
    assert [(c.sign, c.line) for c in part.default_clefs] == [("G", 2)]
    assert [(c.sign, c.line) for c in part.measures[0].clefs] == [("G", 2)]
    assert report["clefs_updated"] is True


def test_update_clefs_false_preserves_a_multi_staff_configuration() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="kb")
    part = score.parts[0]
    custom = [
        ClefSpec(sign="G", line=2, staff=1),
        ClefSpec(sign="C", line=3, staff=2),
    ]
    part.default_clefs = custom
    part.measures[0].clefs = [item.model_copy(deep=True) for item in custom]
    replaced, _ = replace_part_instrument(
        score, part_id=part.id, target=get_instrument_profile("harpsichord"),
        update_clefs=False,
    )
    assert [(c.sign, c.line, c.staff) for c in replaced.parts[0].default_clefs] == [
        ("G", 2, 1),
        ("C", 3, 2),
    ]


def test_update_clefs_true_covers_every_staff_of_a_multi_staff_target() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="kb2")
    replaced, _ = replace_part_instrument(
        score, part_id=score.parts[0].id, target=get_instrument_profile("organ"),
        update_clefs=True,
    )
    part = replaced.parts[0]
    assert part.staves == 3
    assert [(c.sign, c.staff) for c in part.default_clefs] == [("G", 1), ("F", 2), ("F", 3)]


def test_staff_count_is_kept_when_existing_notation_needs_it() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="kb3")
    part = score.parts[0]
    part.measures[0].events = [note("low", "C", 3, duration="1/1", staff=2)]
    replaced, report = replace_part_instrument(
        score, part_id=part.id, target=get_instrument_profile("flute")
    )
    assert replaced.parts[0].staves == 2
    assert any("staff count kept" in item for item in report["metadata_notes"])


# --------------------------------------------------- sounding-pitch preservation
@pytest.mark.parametrize(
    "source, target",
    [
        ("bb-clarinet", "a-clarinet"),
        ("bb-clarinet", "bass-clarinet"),
        ("alto-saxophone", "baritone-saxophone"),
        ("horn", "bb-trumpet"),
        ("flute", "piccolo"),
        ("contrabass", "violoncello"),
        ("contrabassoon", "bassoon"),
        ("piccolo", "flute"),
    ],
)
def test_sounding_pitch_survives_instrument_replacement(source: str, target: str) -> None:
    score = _single_part_score(
        source,
        [
            note("n1", "C", 4, offset="0/1", duration="1/4"),
            note("n2", "E", 4, offset="1/4", duration="1/4"),
            note("n3", "G", 4, offset="1/2", duration="1/2"),
        ],
    )
    part = score.parts[0]
    before = [
        sounding_midi(pitch, part.transpose)
        for event in part.measures[0].events
        for pitch in event.pitches
    ]
    replaced, report = replace_part_instrument(
        score, part_id=part.id, target=get_instrument_profile(target)
    )
    after_part = replaced.parts[0]
    after = [
        sounding_midi(pitch, after_part.transpose)
        for event in after_part.measures[0].events
        for pitch in event.pitches
    ]
    assert before == after
    assert report["sounding_pitch_mismatches"] == 0


def test_written_pitch_preservation_changes_sounding_pitch() -> None:
    score = _single_part_score("bb-clarinet", [note("n1", "C", 5, duration="1/1")])
    replaced, report = replace_part_instrument(
        score,
        part_id=score.parts[0].id,
        target=get_instrument_profile("alto-saxophone"),
        preserve="written_pitch",
    )
    pitch = replaced.parts[0].measures[0].events[0].pitches[0]
    assert (pitch.step, pitch.octave) == ("C", 5)
    assert report["written_interval"] == {"diatonic": 0, "chromatic": 0}


def test_instrument_change_transposition_persists_across_measures() -> None:
    score = build_score(instruments=["bb-clarinet"], measures=3, document_id="ic")
    part = score.parts[0]
    part.measures[1].instrument_changes = [
        InstrumentChangeSpec(
            id="ic1",
            offset="0/1",
            staff=1,
            instrument_id="a-clarinet",
            instrument_name="Clarinet in A",
            transpose=TransposeSpec(diatonic=-2, chromatic=-3),
        )
    ]
    first, _ = active_instrument_state(part, 1, 1, "0/1")
    second, change = active_instrument_state(part, 2, 1, "0/1")
    third, _ = active_instrument_state(part, 3, 1, "0/1")
    assert first is not None and first.total_chromatic() == -2
    assert second is not None and second.total_chromatic() == -3
    assert change is not None and change.instrument_id == "a-clarinet"
    # The change stays in force after its own measure.
    assert third is not None and third.total_chromatic() == -3


# --------------------------------------------------------------- range engine
def test_range_report_identifies_every_required_field() -> None:
    score = _single_part_score(
        "flute", [note("high", "C", 8, duration="1/1")]
    )
    report = evaluate_part_ranges(score, score.parts[0].id, range_tier="standard")
    assert report["checked_pitches"] == 1
    assert report["valid"] is False
    violation = report["violations_at_selected_tier"][0]
    for field in (
        "part_id",
        "part_name",
        "staff",
        "voice",
        "measure",
        "measure_label",
        "measure_index",
        "offset",
        "written_pitch",
        "written_midi",
        "sounding_midi",
        "representation",
        "tier",
        "severity",
        "violated_range",
        "direction",
        "distance_semitones",
    ):
        assert field in violation
    assert violation["direction"] == "above"
    assert violation["severity"] == TIER_SEVERITY[violation["tier"]]


def test_range_severity_escalates_by_tier() -> None:
    profile = get_instrument_profile("flute")
    comfortable = profile.comfortable_sounding_pitch_range
    standard = profile.sounding_pitch_range
    absolute = profile.absolute_sounding_pitch_range
    assert comfortable and standard and absolute
    # A pitch just above the comfortable maximum but inside the standard range.
    score = _single_part_score(
        "flute",
        [
            note("only", "A", 6, duration="1/1"),
        ],
    )
    report = evaluate_part_ranges(score, score.parts[0].id, range_tier="comfortable")
    tiers = {item["tier"] for item in report["violations"]}
    assert "comfortable" in tiers
    assert "absolute" not in tiers
    assert report["highest_severity"] == "info"


def test_range_report_distinguishes_written_and_sounding_violations() -> None:
    score = _single_part_score("bb-clarinet", [note("low", "C", 2, duration="1/1")])
    report = evaluate_part_ranges(score, score.parts[0].id, range_tier="absolute")
    representations = {item["representation"] for item in report["violations"]}
    assert representations == {"written", "sounding"}
    for item in report["violations"]:
        assert item["written_midi"] != item["sounding_midi"]


def test_instrument_change_revalidates_with_the_new_instrument() -> None:
    score = build_score(instruments=["flute"], measures=2, document_id="icr")
    part = score.parts[0]
    part.measures[1].instrument_changes = [
        InstrumentChangeSpec(
            id="ic1", offset="0/1", staff=1, instrument_id="piccolo",
            instrument_name="Piccolo",
        )
    ]
    # C4 is fine on flute and far below the piccolo's range.
    part.measures[0].events = [note("ok", "C", 4, duration="1/1")]
    part.measures[1].events = [note("bad", "C", 4, duration="1/1")]
    report = evaluate_part_ranges(score, part.id, range_tier="standard")
    assert report["instrument_changes"]
    assert report["instrument_changes"][0]["instrument_id"] == "piccolo"
    offending = {item["event_id"] for item in report["violations_at_selected_tier"]}
    assert "bad" in offending
    assert "ok" not in offending


def test_octave_shift_helper() -> None:
    from src.models import PitchRangeSpec

    allowed = PitchRangeSpec(minimum=60, maximum=72)
    assert octave_shift_into(66, allowed) == 0
    assert octave_shift_into(54, allowed) == 12
    assert octave_shift_into(84, allowed) == -12
    assert octave_shift_into(200, allowed) is None
    assert octave_shift_into(66, None) == 0


def test_octave_suggestions_group_contiguous_passages() -> None:
    score = build_score(instruments=["flute"], measures=3, document_id="oct")
    part = score.parts[0]
    # Two measures a fifth too low, then one in range: one passage, not five notes.
    part.measures[0].events = [
        note("a", "C", 3, offset="0/1", duration="1/2"),
        note("b", "D", 3, offset="1/2", duration="1/2"),
    ]
    part.measures[1].events = [
        note("c", "E", 3, offset="0/1", duration="1/2"),
        note("d", "F", 3, offset="1/2", duration="1/2"),
    ]
    part.measures[2].events = [note("e", "G", 4, duration="1/1")]
    passages = suggest_octave_passages(score, part.id, range_tier="standard")
    assert len(passages) == 1
    passage = passages[0]
    assert passage.semitones == 12
    assert passage.start_measure == 1
    assert passage.end_measure == 2
    assert passage.event_ids == ["a", "b", "c", "d"]
    assert passage.resolves is True


def test_auto_octave_is_never_implicit_and_moves_whole_passages() -> None:
    def make() -> ScoreSpec:
        score = build_score(instruments=["flute"], measures=1, document_id="auto")
        score.parts[0].measures[0].events = [
            note("a", "C", 3, offset="0/1", duration="1/2"),
            note("b", "E", 3, offset="1/2", duration="1/2"),
        ]
        return score

    reported, report = replace_part_instrument(
        make(), part_id="P1-flute", target=get_instrument_profile("flute")
    )
    assert report["range_policy"] == "report"
    assert report["octave_adjustments"] == []
    original = [
        pitch.octave
        for event in reported.parts[0].measures[0].events
        for pitch in event.pitches
    ]
    assert original == [3, 3]

    suggested, suggest_report = replace_part_instrument(
        make(),
        part_id="P1-flute",
        target=get_instrument_profile("flute"),
        range_policy="suggest_octaves",
    )
    assert suggest_report["octave_suggestions"]
    assert suggest_report["octave_adjustments"] == []
    assert [
        pitch.octave
        for event in suggested.parts[0].measures[0].events
        for pitch in event.pitches
    ] == [3, 3]

    moved, auto_report = replace_part_instrument(
        make(),
        part_id="P1-flute",
        target=get_instrument_profile("flute"),
        range_policy="auto_octave",
    )
    assert auto_report["octave_adjustments"]
    assert {item["semitones"] for item in auto_report["octave_adjustments"]} == {12}
    assert [
        pitch.octave
        for event in moved.parts[0].measures[0].events
        for pitch in event.pitches
    ] == [4, 4]


def test_range_policy_fail_raises() -> None:
    score = _single_part_score("flute", [note("high", "C", 8, duration="1/1")])
    with pytest.raises(ValueError, match="outside the target"):
        replace_part_instrument(
            score,
            part_id=score.parts[0].id,
            target=get_instrument_profile("flute"),
            range_policy="fail",
        )


def test_replacement_updates_playback_and_percussion_metadata() -> None:
    score = _single_part_score("flute", [note("n1", "C", 5, duration="1/1")])
    replaced, _ = replace_part_instrument(
        score, part_id=score.parts[0].id, target=get_instrument_profile("snare-drum")
    )
    part = replaced.parts[0]
    assert part.percussion is True
    assert part.midi_channel == 10
    assert part.midi_unpitched is not None
    assert part.musescore_instrument_id == "snare-drum"


def test_unknown_part_raises() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="unknown")
    with pytest.raises(KeyError):
        evaluate_part_ranges(score, "nope")
    with pytest.raises(KeyError):
        replace_part_instrument(score, part_id="nope", target=get_instrument_profile("flute"))


def test_a_replaced_instrument_keeps_each_notes_own_tie_and_finger() -> None:
    score = build_score(instruments=["flute"], measures=2, document_id="keeps")
    first, second = score.parts[0].measures
    chord = note("a", "C", 5, duration="1/1")
    chord.pitches = [PitchSpec(step="C", octave=5, ties=["start"], fingering="1"),
                     PitchSpec(step="E", octave=5)]
    arrival = note("b", "C", 5, duration="1/1")
    arrival.pitches = [PitchSpec(step="C", octave=5, ties=["stop"]),
                       PitchSpec(step="F", octave=5)]
    first.events, second.events = [chord], [arrival]
    replaced, _ = replace_part_instrument(score, part_id=score.parts[0].id,
                                          target=get_instrument_profile("bb-clarinet"))
    moved = [[(p.step, p.ties, p.fingering) for p in event.pitches]
             for measure in replaced.parts[0].measures for event in measure.events]
    assert moved == [[("D", ["start"], "1"), ("F", [], None)],
                     [("D", ["stop"], None), ("G", [], None)]]
