"""Structural and rhythmic validation."""

from __future__ import annotations

import pytest

from src.models import (
    BarlineSpec,
    DirectionSpec,
    EventSpec,
    MeasureSpec,
    PartSpec,
    PitchSpec,
    ScoreSpec,
    SpannerMark,
    TimeSignatureSpec,
    normalize_measure_identity,
)
from src.models.score import EndingSpec, KeySignatureSpec, RepeatSpec
from src.score.notation import measure_events
from src.score.validator import duration_to_ticks, validate_score


def score_with(
    events: list[EventSpec],
    *,
    directions: list[DirectionSpec] | None = None,
    beats: str = "2",
    beat_type: int = 4,
    divisions: int = 480,
    actual_duration: str | None = None,
) -> ScoreSpec:
    return normalize_measure_identity(
        ScoreSpec(
            title="Validation",
            divisions=divisions,
            default_time=TimeSignatureSpec(beats=beats, beat_type=beat_type),
            parts=[
                PartSpec(
                    id="P1",
                    name="Part",
                    measures=[
                        MeasureSpec(
                            number=1,
                            events=events,
                            directions=directions or [],
                            actual_duration=actual_duration,
                        )
                    ],
                )
            ],
        )
    )


def codes(report) -> set[str]:
    return {item.code for item in report.errors} | {item.code for item in report.warnings}


def rest(event_id: str, offset: str, duration: str, **kwargs) -> EventSpec:
    return EventSpec(id=event_id, kind="rest", offset=offset, duration=duration,
                     **kwargs)


def note(event_id: str, offset: str, duration: str, **kwargs) -> EventSpec:
    return EventSpec(
        id=event_id,
        kind="note",
        offset=offset,
        duration=duration,
        pitches=[PitchSpec(step="C", octave=4)],
        **kwargs,
    )


# ------------------------------------------------------------------- helpers
def test_duration_to_ticks() -> None:
    from fractions import Fraction

    assert duration_to_ticks(Fraction(1, 4), 480) == 480
    assert duration_to_ticks(Fraction(1, 1), 480) == 1920
    assert duration_to_ticks(Fraction(1, 12), 480) == 160
    assert duration_to_ticks(Fraction(1, 7), 480) is None


# -------------------------------------------------------------------- rhythm
def test_overlap_is_an_error_even_in_draft_mode() -> None:
    report = validate_score(
        score_with([note("a", "0", "1/4"), note("b", "1/8", "1/4")])
    )
    assert "VOICE_OVERLAP" in codes(report)
    assert report.valid is False


def test_gap_is_only_an_error_in_strict_mode() -> None:
    score = score_with([note("a", "0", "1/4"), note("b", "3/8", "1/8")])
    assert "VOICE_GAP" not in codes(validate_score(score))
    strict = validate_score(score, strict_rhythm=True)
    assert "VOICE_GAP" in codes(strict)


def test_incomplete_voice_is_reported_in_strict_mode() -> None:
    report = validate_score(score_with([note("a", "0", "1/4")]), strict_rhythm=True)
    assert "VOICE_INCOMPLETE" in codes(report)


def test_complete_measure_passes_strict_validation() -> None:
    report = validate_score(
        score_with([note("a", "0", "1/4"), note("b", "1/4", "1/4")]), strict_rhythm=True
    )
    assert report.valid is True
    assert report.checked_events == 2
    assert report.checked_measures == 1
    assert report.checked_parts == 1


def test_event_beyond_the_measure_is_an_error() -> None:
    report = validate_score(score_with([note("a", "0", "1/1")]))
    assert "EVENT_OUTSIDE_MEASURE" in codes(report)


def test_event_starting_beyond_the_measure_is_an_error() -> None:
    report = validate_score(score_with([note("a", "3/4", "1/8")]))
    assert "EVENT_OUTSIDE_MEASURE" in codes(report)


def test_actual_duration_overrides_the_time_signature() -> None:
    report = validate_score(
        score_with([note("a", "0", "1/8")], actual_duration="1/8"),
        strict_rhythm=True,
    )
    assert report.valid is True


def test_non_positive_measure_duration_is_an_error() -> None:
    score = score_with([note("a", "0", "1/4")])
    score.parts[0].measures[0].actual_duration = "0/1"
    report = validate_score(score)
    assert "INVALID_MEASURE_DURATION" in codes(report)


def test_non_integral_ticks_are_reported() -> None:
    report = validate_score(score_with([note("a", "0", "1/7")], divisions=480))
    assert "NON_INTEGRAL_DURATION_TICKS" in codes(report)


def test_non_integral_offset_ticks_are_reported() -> None:
    report = validate_score(
        score_with([note("a", "1/7", "1/8")], divisions=480, beats="4")
    )
    assert "NON_INTEGRAL_OFFSET_TICKS" in codes(report)


def test_non_integral_measure_ticks_are_reported() -> None:
    score = score_with([note("a", "0", "1/4")], divisions=3)
    score.parts[0].measures[0].actual_duration = "1/7"
    report = validate_score(score)
    assert "NON_INTEGRAL_MEASURE_TICKS" in codes(report)


def test_grace_notes_do_not_break_the_rhythm() -> None:
    grace = EventSpec(
        id="g",
        kind="note",
        offset="0",
        duration="0/1",
        notated_duration="1/8",
        grace="acciaccatura",
        pitches=[PitchSpec(step="D", octave=5)],
    )
    report = validate_score(
        score_with([grace, note("a", "0", "1/4"), note("b", "1/4", "1/4")]),
        strict_rhythm=True,
    )
    assert report.valid is True


def test_duplicate_event_ids_are_reported() -> None:
    score = score_with([note("a", "0", "1/4")])
    # Bypass the measure-level uniqueness check to reach the validator's own.
    score.parts[0].measures[0].events.append(note("a", "1/4", "1/4"))
    report = validate_score(score)
    assert "DUPLICATE_EVENT_ID" in codes(report)


# ---------------------------------------------------------------- structure
def test_measure_misalignment_between_parts_is_reported() -> None:
    score = normalize_measure_identity(
        ScoreSpec(
            title="Misaligned",
            parts=[
                PartSpec(id="P1", name="A", measures=[MeasureSpec(number=1)]),
                PartSpec(id="P2", name="B", measures=[MeasureSpec(number=1)]),
            ],
        )
    )
    # Force a divergence the model validator cannot see, to exercise the
    # validator's own alignment check.
    score.parts[1].measures.append(MeasureSpec(number=2))
    report = validate_score(score)
    assert "MEASURE_ALIGNMENT" in codes(report)


def test_differing_effective_meter_between_parts_is_a_warning() -> None:
    score = normalize_measure_identity(
        ScoreSpec(
            title="Meters",
            default_time=TimeSignatureSpec(beats="4", beat_type=4),
            parts=[
                PartSpec(id="P1", name="A", measures=[MeasureSpec(number=1)]),
                PartSpec(
                    id="P2",
                    name="B",
                    measures=[
                        MeasureSpec(number=1, time=TimeSignatureSpec(beats="3", beat_type=4))
                    ],
                ),
            ],
        )
    )
    report = validate_score(score)
    assert "PART_TIME_SIGNATURE_DIFFERENCE" in codes(report)


def test_empty_measure_warns_in_strict_mode() -> None:
    score = score_with([])
    report = validate_score(score, strict_rhythm=True)
    assert "EMPTY_MEASURE_AUTO_REST" in codes(report)


def test_multi_measure_rest_suppresses_the_empty_measure_warning() -> None:
    score = score_with([])
    score.parts[0].measures[0].multiple_rest = 2
    report = validate_score(score, strict_rhythm=True)
    assert "EMPTY_MEASURE_AUTO_REST" not in codes(report)


# ----------------------------------------------------------------- spanners
def test_unbalanced_event_spanner_stop_is_an_error() -> None:
    score = score_with(
        [
            note("a", "0", "1/4", slurs=[SpannerMark(type="stop")]),
            note("b", "1/4", "1/4"),
        ]
    )
    report = validate_score(score)
    assert "SPANNER_STOP_WITHOUT_START" in codes(report)


def test_open_event_spanner_is_a_draft_warning_and_a_strict_error() -> None:
    score = score_with(
        [
            note("a", "0", "1/4", slurs=[SpannerMark(type="start")]),
            note("b", "1/4", "1/4"),
        ]
    )
    draft = validate_score(score)
    assert "OPEN_SPANNER_DRAFT" in codes(draft)
    assert draft.valid is True
    strict = validate_score(score, strict_rhythm=True)
    assert "UNCLOSED_SPANNER" in codes(strict)
    assert strict.valid is False


def test_balanced_event_spanners_pass() -> None:
    score = score_with(
        [
            note("a", "0", "1/4", slurs=[SpannerMark(type="start")]),
            note("b", "1/4", "1/4", slurs=[SpannerMark(type="stop")]),
        ]
    )
    assert validate_score(score, strict_rhythm=True).valid is True


@pytest.mark.parametrize(
    "kind, start, stop",
    [
        ("wedge", "crescendo", "stop"),
        ("octave_shift", "down", "stop"),
        ("dashes", "start", "stop"),
        ("bracket", "start", "stop"),
        ("pedal", "start", "stop"),
    ],
)
def test_direction_spanners_are_balance_checked(kind: str, start: str, stop: str) -> None:
    unbalanced = score_with(
        [note("a", "0", "1/4"), note("b", "1/4", "1/4")],
        directions=[DirectionSpec(id="d1", kind=kind, value=stop, offset="0/1")],
    )
    assert "DIRECTION_SPANNER_STOP_WITHOUT_START" in codes(validate_score(unbalanced))

    balanced = score_with(
        [note("a", "0", "1/4"), note("b", "1/4", "1/4")],
        directions=[
            DirectionSpec(id="d1", kind=kind, value=start, offset="0/1"),
            DirectionSpec(id="d2", kind=kind, value=stop, offset="1/4"),
        ],
    )
    assert validate_score(balanced, strict_rhythm=True).valid is True

    open_only = score_with(
        [note("a", "0", "1/4"), note("b", "1/4", "1/4")],
        directions=[DirectionSpec(id="d1", kind=kind, value=start, offset="0/1")],
    )
    assert "OPEN_DIRECTION_SPANNER_DRAFT" in codes(validate_score(open_only))
    assert "UNCLOSED_DIRECTION_SPANNER" in codes(
        validate_score(open_only, strict_rhythm=True)
    )


def test_point_directions_are_not_balance_checked() -> None:
    score = score_with(
        [note("a", "0", "1/4"), note("b", "1/4", "1/4")],
        directions=[DirectionSpec(id="d1", kind="dynamic", value="mf", offset="0/1")],
    )
    assert validate_score(score, strict_rhythm=True).valid is True


def test_direction_beyond_the_measure_is_an_error() -> None:
    score = score_with(
        [note("a", "0", "1/4"), note("b", "1/4", "1/4")],
        directions=[DirectionSpec(id="d1", kind="dynamic", value="mf", offset="1/1")],
    )
    assert "DIRECTION_OUTSIDE_MEASURE" in codes(validate_score(score))


def test_non_integral_direction_offset_is_an_error() -> None:
    score = score_with(
        [note("a", "0", "1/4"), note("b", "1/4", "1/4")],
        directions=[DirectionSpec(id="d1", kind="dynamic", value="mf", offset="1/7")],
    )
    assert "NON_INTEGRAL_DIRECTION_OFFSET" in codes(validate_score(score))


def test_report_serializes_to_json() -> None:
    report = validate_score(score_with([note("a", "0", "1/1")]))
    payload = report.as_dict()
    assert payload["valid"] is False
    assert payload["errors"][0]["code"] == "EVENT_OUTSIDE_MEASURE"
    assert payload["errors"][0]["part_id"] == "P1"
    assert payload["errors"][0]["measure_number"] == 1
    assert "details" in payload["errors"][0]


# ---------------------------------------------------------------------- ties
def two_bar_score(first: list[EventSpec], second: list[EventSpec]) -> ScoreSpec:
    return normalize_measure_identity(
        ScoreSpec(
            title="Ties",
            divisions=480,
            default_time=TimeSignatureSpec(beats="2", beat_type=4),
            parts=[
                PartSpec(
                    id="P1",
                    name="Part",
                    measures=[
                        MeasureSpec(number=1, events=first),
                        MeasureSpec(number=2, events=second),
                    ],
                )
            ],
        )
    )


def test_a_tie_that_never_arrives_is_reported() -> None:
    """A tie with no matching end is reported, although the exporter would draw it anyway."""
    report = validate_score(
        two_bar_score(
            [note("n1", "0/1", "1/2", ties=["start"])],
            [note("n2", "0/1", "1/2")],
        ),
        strict_rhythm=True,
    )
    assert not report.valid
    assert "TIE_START_WITHOUT_STOP" in codes(report)


def test_a_tie_that_arrives_where_nothing_was_left_open() -> None:
    report = validate_score(
        two_bar_score(
            [note("n1", "0/1", "1/2")],
            [note("n2", "0/1", "1/2", ties=["stop"])],
        ),
        strict_rhythm=True,
    )
    assert "TIE_STOP_WITHOUT_START" in codes(report)


def test_a_matched_tie_is_clean() -> None:
    report = validate_score(
        two_bar_score(
            [note("n1", "0/1", "1/2", ties=["start"])],
            [note("n2", "0/1", "1/2", ties=["stop"])],
        ),
        strict_rhythm=True,
    )
    assert report.valid
    assert not {"TIE_START_WITHOUT_STOP", "TIE_STOP_WITHOUT_START"} & codes(report)


def test_a_tie_is_matched_by_pitch_not_just_by_voice() -> None:
    """A chord that ties one note and moves the other is correct notation.

    The E steps up to F and the C is held. Counting ties per voice would call
    this balanced whichever note carried them; matching by pitch is what makes
    the wrong version - a tie on the whole chord - visible.
    """
    held = PitchSpec(step="C", octave=5, ties=["start"])
    arrival = PitchSpec(step="C", octave=5, ties=["stop"])
    right = validate_score(
        two_bar_score(
            [EventSpec(id="c1", kind="note", offset="0/1", duration="1/2",
                       pitches=[PitchSpec(step="E", octave=4), held])],
            [EventSpec(id="c2", kind="note", offset="0/1", duration="1/2",
                       pitches=[PitchSpec(step="F", octave=4), arrival])],
        ),
        strict_rhythm=True,
    )
    assert right.valid

    wrong = validate_score(
        two_bar_score(
            [EventSpec(id="c1", kind="note", offset="0/1", duration="1/2",
                       pitches=[PitchSpec(step="E", octave=4),
                                PitchSpec(step="C", octave=5)],
                       ties=["start"])],
            [EventSpec(id="c2", kind="note", offset="0/1", duration="1/2",
                       pitches=[PitchSpec(step="F", octave=4),
                                PitchSpec(step="C", octave=5)],
                       ties=["stop"])],
        ),
        strict_rhythm=True,
    )
    assert not wrong.valid
    assert {"TIE_START_WITHOUT_STOP", "TIE_STOP_WITHOUT_START"} <= codes(wrong)


def test_ties_on_two_staves_do_not_end_each_other() -> None:
    """Voice 1 of the right hand and voice 1 of the left are different voices.

    The right hand ties its C into the next bar and the left hand ends a tie on
    the same C that it never began: keyed without the staff, the two looked
    like one matched tie and neither mistake was reported.
    """
    score = normalize_measure_identity(ScoreSpec(
        title="Ties", default_time=TimeSignatureSpec(beats="2", beat_type=4),
        parts=[PartSpec(id="P1", name="Piano", staves=2, measures=[
            MeasureSpec(number=1, events=[note("rh", "0/1", "1/2", ties=["start"], staff=1),
                                          note("lh", "0/1", "1/2", staff=2)]),
            MeasureSpec(number=2, events=[note("rh2", "0/1", "1/2", staff=1),
                                          note("lh2", "0/1", "1/2", ties=["stop"], staff=2)]),
        ])]))
    report = validate_score(score, strict_rhythm=True)
    assert {"TIE_START_WITHOUT_STOP", "TIE_STOP_WITHOUT_START"} <= codes(report)
    open_tie = next(item for item in report.errors if item.code == "TIE_START_WITHOUT_STOP")
    assert "staff 1" in open_tie.message


def test_an_open_tie_is_only_a_warning_in_draft_mode() -> None:
    report = validate_score(
        two_bar_score(
            [note("n1", "0/1", "1/2", ties=["start"])],
            [note("n2", "0/1", "1/2")],
        ),
    )
    assert report.valid
    assert "OPEN_TIE_DRAFT" in codes(report)


def test_beams_on_some_notes_but_not_others_are_reported() -> None:
    """Beams are all or nothing, because that is how MuseScore reads them.

    A file with any beam in it is taken as fully beamed: MuseScore stops
    grouping the music itself and draws every note without a beam with a flag,
    in every part, not only the one the beams were written in. The pair left
    without beams here would be drawn as two flagged quavers.
    """
    from src.models import BeamSpec

    events = [note("n1", "0/1", "1/8"), note("n2", "1/8", "1/8"),
              note("n3", "1/4", "1/8"), note("n4", "3/8", "1/8")]
    events[0].beams = [BeamSpec(number=1, value="begin")]
    events[1].beams = [BeamSpec(number=1, value="end")]
    report = validate_score(score_with(events), strict_rhythm=True)
    assert report.valid, "a partly beamed score is still valid MusicXML"
    assert "PARTIAL_BEAMS" in codes(report)
    issue = next(item for item in report.warnings
                 if item.code == "PARTIAL_BEAMS")
    assert issue.details["beamed"] == 2
    assert issue.details["unbeamed"] == 2
    assert [item["event_id"] for item in issue.details["first_measures"]] == [
        "n3", "n4"]


def test_a_note_alone_in_its_group_is_not_reported() -> None:
    """A quaver with no neighbour is drawn with a flag, which is correct.

    The check has to tell that apart from a beam nobody wrote, or it would fire
    on every score that beams anything at all.
    """
    from src.models import BeamSpec

    events = [note("n1", "0/1", "1/8"), note("n2", "1/8", "1/8"),
              note("n3", "1/4", "1/8"), rest("r1", "3/8", "1/8")]
    events[0].beams = [BeamSpec(number=1, value="begin")]
    events[1].beams = [BeamSpec(number=1, value="end")]
    report = validate_score(score_with(events), strict_rhythm=True)
    assert "PARTIAL_BEAMS" not in codes(report)


def test_a_score_with_no_beams_at_all_is_not_reported() -> None:
    report = validate_score(
        score_with([note("n1", "0/1", "1/8"), note("n2", "1/8", "1/8"),
                    note("n3", "1/4", "1/4")]),
        strict_rhythm=True,
    )
    assert "PARTIAL_BEAMS" not in codes(report)


def _reading_score(parts: list[PartSpec]) -> ScoreSpec:
    return ScoreSpec(document_id="d", title="t", parts=parts)


def _bar(number: int, source: str, part_id: str) -> MeasureSpec:
    return MeasureSpec(number=number,
                       events=measure_events(source, f"{part_id}-m{number}"))


def _codes(score: ScoreSpec) -> list[str]:
    report = validate_score(score)
    return [issue.code for issue in report.warnings]


def test_a_staff_named_for_two_players_with_one_voice_is_flagged() -> None:
    """Where the pair diverges they are two voices; a chord makes both play
    the same rhythm, silently."""
    part = PartSpec(id="cor12", name="Corno 1.2 (F)",
                    measures=[_bar(1, "c4,e4:1/2 d4,f4:1/2", "cor12")])
    assert "SHARED_STAFF_ONE_VOICE" in _codes(_reading_score([part]))


def test_a_staff_named_for_two_players_that_uses_both_is_not() -> None:
    events = measure_events("c4:1/2 d4:1/2", "a")
    lower = measure_events("e3:1/1", "b")
    for event in lower:
        event.voice = 2
    part = PartSpec(id="cor12", name="Corno 1.2 (F)",
                    measures=[MeasureSpec(number=1, events=events + lower)])
    assert "SHARED_STAFF_ONE_VOICE" not in _codes(_reading_score([part]))


def test_a_solo_part_is_never_flagged_for_one_voice() -> None:
    part = PartSpec(id="fl1", name="Flauto 1",
                    measures=[_bar(1, "c5:1/2 d5:1/2", "fl1")])
    assert "SHARED_STAFF_ONE_VOICE" not in _codes(_reading_score([part]))


def test_a_slur_that_matches_a_tuplet_is_flagged() -> None:
    """A tuplet prints a bracket over it, and a bracket read twice is a slur."""
    part = PartSpec(id="fl1", name="Flauto 1",
                    measures=[_bar(1, "{3:2 c5:1/4( d5:1/4 e5:1/4)} r:1/2",
                                   "fl1")])
    assert "SLUR_MATCHES_A_TUPLET" in _codes(_reading_score([part]))


def test_a_slur_that_reaches_past_the_tuplet_is_not() -> None:
    part = PartSpec(id="fl1", name="Flauto 1",
                    measures=[_bar(1, "{3:2 c5:1/4( d5:1/4 e5:1/4} f5:1/4) r:1/4",
                                   "fl1")])
    assert "SLUR_MATCHES_A_TUPLET" not in _codes(_reading_score([part]))


def test_grace_notes_after_a_trilled_bar_are_flagged() -> None:
    """They are the trill's termination, printed on the other side of the line."""
    part = PartSpec(
        id="fl1", name="Flauto 1",
        measures=[_bar(1, "c5:1/1T", "fl1"),
                  _bar(2, "b4:1/16g c5:1/16g d5:1/2 r:1/2", "fl1")],
    )
    assert "GRACE_RUN_AFTER_A_TRILL" in _codes(_reading_score([part]))


def test_grace_notes_after_an_ordinary_bar_are_not() -> None:
    part = PartSpec(
        id="fl1", name="Flauto 1",
        measures=[_bar(1, "c5:1/1", "fl1"),
                  _bar(2, "b4:1/16g c5:1/16g d5:1/2 r:1/2", "fl1")],
    )
    assert "GRACE_RUN_AFTER_A_TRILL" not in _codes(_reading_score([part]))


def _with_directions(bar: MeasureSpec, *directions: DirectionSpec) -> MeasureSpec:
    bar.directions = list(directions)
    return bar


def test_a_dynamic_on_a_rest_before_a_note_is_flagged() -> None:
    """A dynamic is printed under its note; entered by bar it lands on beat one."""
    bar = _with_directions(_bar(1, "r:1/4 c5:1/2 r:1/4", "tr1"),
                           DirectionSpec(id="d1", kind="dynamic", offset="0/1",
                                         value="p"))
    part = PartSpec(id="tr1", name="Tromba 1", measures=[bar])
    assert "DYNAMIC_ON_A_REST" in _codes(_reading_score([part]))


def test_a_dynamic_under_its_note_is_not() -> None:
    bar = _with_directions(_bar(1, "r:1/4 c5:1/2 r:1/4", "tr1"),
                           DirectionSpec(id="d1", kind="dynamic", offset="1/4",
                                         value="p"))
    part = PartSpec(id="tr1", name="Tromba 1", measures=[bar])
    assert "DYNAMIC_ON_A_REST" not in _codes(_reading_score([part]))


def test_a_dynamic_in_a_bar_of_rests_is_not() -> None:
    """Nothing follows it in the bar, so there is no note it could belong to."""
    bar = _with_directions(_bar(1, "r:1/1", "tr1"),
                           DirectionSpec(id="d1", kind="dynamic", offset="0/1",
                                         value="p"))
    part = PartSpec(id="tr1", name="Tromba 1", measures=[bar])
    assert "DYNAMIC_ON_A_REST" not in _codes(_reading_score([part]))


def test_a_natural_after_a_flat_with_no_sign_is_flagged() -> None:
    """The page prints the natural, or the note is still flat and tied."""
    part = PartSpec(id="tr1", name="Tromba 1",
                    measures=[_bar(1, "f4:1/2 e_4:1/2", "tr1"),
                              _bar(2, "e4:1/2 f4:1/2", "tr1")])
    assert "ACCIDENTAL_CANCELLED_WITHOUT_A_SIGN" in _codes(_reading_score([part]))


def test_a_natural_not_carried_through_its_bar_is_flagged() -> None:
    """E natural, then a bare E in a key with E sharp: the page meant natural."""
    bar = MeasureSpec(number=1, events=measure_events(
        "en5:1/2% e5:1/4 e5:1/4", "tr1-m1", key_fifths=6))
    part = PartSpec(id="tr1", name="Sax", measures=[bar])
    bar.key = KeySignatureSpec(fifths=6)
    assert _codes(_reading_score([part])).count("ACCIDENTAL_NOT_CARRIED") == 1


def test_a_natural_carried_through_its_bar_is_not_flagged() -> None:
    bar = MeasureSpec(number=1, events=measure_events(
        "en5:1/2% en5:1/4 en5:1/4", "tr1-m1", key_fifths=6))
    bar.key = KeySignatureSpec(fifths=6)
    part = PartSpec(id="tr1", name="Sax", measures=[bar])
    assert "ACCIDENTAL_NOT_CARRIED" not in _codes(_reading_score([part]))


def test_a_printed_return_to_the_key_is_not_flagged() -> None:
    bar = MeasureSpec(number=1, events=measure_events(
        "en5:1/2% e5:1/2%", "tr1-m1", key_fifths=6))
    bar.key = KeySignatureSpec(fifths=6)
    part = PartSpec(id="tr1", name="Sax", measures=[bar])
    assert "ACCIDENTAL_NOT_CARRIED" not in _codes(_reading_score([part]))


def test_a_tied_note_keeps_its_accidental_and_is_not_flagged() -> None:
    part = PartSpec(id="tr1", name="Tromba 1",
                    measures=[_bar(1, "f4:1/2 e_4:1/2~", "tr1"),
                              _bar(2, "e_4:1/2+ f4:1/2", "tr1")])
    assert "ACCIDENTAL_CANCELLED_WITHOUT_A_SIGN" not in _codes(_reading_score([part]))


def test_a_printed_natural_is_not_flagged() -> None:
    first = _bar(1, "f4:1/2 e_4:1/2", "tr1")
    second = _bar(2, "e4:1/2 f4:1/2", "tr1")
    second.events[0].accidental = "natural"
    part = PartSpec(id="tr1", name="Tromba 1", measures=[first, second])
    assert "ACCIDENTAL_CANCELLED_WITHOUT_A_SIGN" not in _codes(_reading_score([part]))


def test_a_change_to_another_accidental_is_not_flagged() -> None:
    """E natural to E flat needs a sign by any rule, and MuseScore prints it."""
    part = PartSpec(id="tr1", name="Tromba 1",
                    measures=[_bar(1, "f4:1/2 e4:1/2", "tr1"),
                              _bar(2, "e_4:1/2 f4:1/2", "tr1")])
    assert "ACCIDENTAL_CANCELLED_WITHOUT_A_SIGN" not in _codes(_reading_score([part]))


def _keyed_bar(number: int, source: str, fifths: int) -> MeasureSpec:
    bar = MeasureSpec(number=number, events=measure_events(
        source, f"tr1-m{number}", key_fifths=fifths))
    bar.key = KeySignatureSpec(fifths=fifths)
    return bar


def test_a_sharp_printed_again_in_its_bar_is_flagged() -> None:
    """F sharp, then F with a sign read as a sharp: the sign was a natural."""
    part = PartSpec(id="tr1", name="Tromba 1",
                    measures=[_keyed_bar(1, "g4:1/4 f4:1/8 f4:1/8%", 4)])
    assert _codes(_reading_score([part])).count("ACCIDENTAL_REPEATED_IN_THE_BAR") == 1


def test_two_reminder_sharps_in_a_row_are_flagged_once() -> None:
    """Both signs entered as seen: the second repeats the first."""
    part = PartSpec(id="tr1", name="Tromba 1",
                    measures=[_keyed_bar(1, "f4:1/4% f4:1/4%", 3)])
    assert _codes(_reading_score([part])).count("ACCIDENTAL_REPEATED_IN_THE_BAR") == 1


def test_a_natural_then_a_sharp_on_one_letter_is_not_flagged() -> None:
    """The chromatic step as the copyist wrote it."""
    part = PartSpec(id="tr1", name="Tromba 1",
                    measures=[_keyed_bar(1, "fn4:1/4% f4:1/4%", 3)])
    assert "ACCIDENTAL_REPEATED_IN_THE_BAR" not in _codes(_reading_score([part]))


def test_a_repeated_sign_in_another_octave_or_voice_is_not_flagged() -> None:
    octave = PartSpec(id="tr1", name="Tromba 1",
                      measures=[_keyed_bar(1, "g5:1/4% g4:1/4%", 3)])
    assert "ACCIDENTAL_REPEATED_IN_THE_BAR" not in _codes(_reading_score([octave]))
    bar = MeasureSpec(number=1, events=(
        measure_events("g5:1/2", "tr1-m1v1", key_fifths=3)
        + measure_events("r:1/4 g5:1/4%", "tr1-m1v2", voice=2, key_fifths=3)))
    bar.key = KeySignatureSpec(fifths=3)
    voices = PartSpec(id="tr1", name="Tromba 1.2", measures=[bar])
    assert "ACCIDENTAL_REPEATED_IN_THE_BAR" not in _codes(_reading_score([voices]))


def test_a_sign_reprinted_on_a_tied_note_is_not_flagged() -> None:
    part = PartSpec(id="tr1", name="Tromba 1",
                    measures=[_keyed_bar(1, "f4:1/4~ f4:1/4+%", 3)])
    assert "ACCIDENTAL_REPEATED_IN_THE_BAR" not in _codes(_reading_score([part]))


def test_a_hairpin_from_downbeat_to_bar_line_is_flagged() -> None:
    bar = _with_directions(
        _bar(1, "c5:1/2 d5:1/2", "tr1"),
        DirectionSpec(id="w1", kind="wedge", offset="0/1", value="crescendo",
                      number=1),
        DirectionSpec(id="w2", kind="wedge", offset="1/1", value="stop",
                      number=1))
    part = PartSpec(id="tr1", name="Tromba 1", measures=[bar])
    assert "HAIRPIN_FILLS_ONE_BAR" in _codes(_reading_score([part]))


def test_a_hairpin_read_off_the_page_is_not() -> None:
    first = _with_directions(
        _bar(1, "r:1/4 c5:3/4", "tr1"),
        DirectionSpec(id="w1", kind="wedge", offset="1/4", value="crescendo",
                      number=1))
    second = _with_directions(
        _bar(2, "d5:1/2 r:1/2", "tr1"),
        DirectionSpec(id="w2", kind="wedge", offset="3/8", value="stop",
                      number=1))
    part = PartSpec(id="tr1", name="Tromba 1", measures=[first, second])
    assert "HAIRPIN_FILLS_ONE_BAR" not in _codes(_reading_score([part]))


# ------------------------------------------------------ repeats that never close
def _whole_bars(count: int, **barlines) -> ScoreSpec:
    """A one-part score of whole-note bars, with barlines on the bars given."""
    measures = []
    for number in range(1, count + 1):
        measure = MeasureSpec(number=number,
                              events=measure_events("c5:1/1", f"m{number}"))
        measure.barlines = barlines.get(f"b{number}", [])
        measures.append(measure)
    return ScoreSpec(document_id="repeats", title="repeats",
                     parts=[PartSpec(id="P1", name="Flute", measures=measures)])


def _repeat_codes(score: ScoreSpec) -> list[tuple[str, int | None]]:
    return [(issue.code, issue.measure_number) for issue in validate_score(score).warnings
            if issue.code in ("REPEAT_NEVER_CLOSED", "ENDING_NEVER_CLOSED")]


def test_a_repeat_that_opens_and_never_closes_is_reported() -> None:
    forward = BarlineSpec(location="left", style="heavy-light",
                          repeat=RepeatSpec(direction="forward"))
    assert _repeat_codes(_whole_bars(6, b2=[forward])) == [("REPEAT_NEVER_CLOSED", 2)]


def test_a_closed_repeat_with_its_endings_is_not() -> None:
    forward = BarlineSpec(location="left", style="heavy-light",
                          repeat=RepeatSpec(direction="forward"))
    first = [BarlineSpec(location="left", ending=EndingSpec(number="1", type="start")),
             BarlineSpec(location="right", style="light-heavy",
                         repeat=RepeatSpec(direction="backward"),
                         ending=EndingSpec(number="1", type="stop"))]
    second = [BarlineSpec(location="left", ending=EndingSpec(number="2", type="start")),
              BarlineSpec(location="right", ending=EndingSpec(number="2",
                                                              type="discontinue"))]
    assert _repeat_codes(_whole_bars(6, b2=[forward], b4=first, b5=second)) == []
    # a backward repeat alone goes back to the start, which is normal
    backward = BarlineSpec(location="right", style="light-heavy",
                           repeat=RepeatSpec(direction="backward"))
    assert _repeat_codes(_whole_bars(4, b3=[backward])) == []


def test_an_ending_that_never_stops_is_reported() -> None:
    started = [BarlineSpec(location="left", ending=EndingSpec(number="1", type="start"))]
    assert _repeat_codes(_whole_bars(4, b3=started)) == [("ENDING_NEVER_CLOSED", 3)]


def test_restarted_numbering_compares_each_bar_with_its_own_time_signature() -> None:
    bars = [MeasureSpec(number=1, stable_id="a"), MeasureSpec(number=2, stable_id="b"),
            MeasureSpec(number=1, stable_id="c", time=TimeSignatureSpec(beats="3", beat_type=4)),
            MeasureSpec(number=2, stable_id="d")]
    score = ScoreSpec(title="Two movements", measure_numbering_restarts=True,
                      parts=[PartSpec(id="P1", name="Flute", measures=bars)])
    report = validate_score(score)
    assert not [w for w in report.warnings if w.code == "PART_TIME_SIGNATURE_DIFFERENCE"]
