"""Beam grouping: the groups an engraver draws, written out.

Each expectation is the grouping an engraver draws for the figure the test
name describes.
"""

from __future__ import annotations

from fractions import Fraction

from src.models import MeasureSpec, PartSpec, ScoreSpec, TimeSignatureSpec
from src.score.beams import beam_measure, beam_score
from src.score.notation import measure_events, voices
from src.score.validator import validate_score


def beamed(source: str, duration: str = "1/2") -> list[str]:
    """The beams of each note of a measure, as ``number:value`` text."""
    events = measure_events(source, "t")
    beam_measure(MeasureSpec(number=1, events=events), Fraction(duration))
    return [" ".join(f"{mark.number}:{mark.value}" for mark in event.beams)
            for event in events]


def test_a_dotted_figure_beams_the_quaver_to_the_semiquaver() -> None:
    """Quaver, semiquaver rest, semiquaver: one beam, drawn over the rest.

    The rest carries no beam of its own - only notes do - and the semiquaver's
    second beam is a hook, because its one neighbour is a quaver.
    """
    assert beamed("d5:1/8 r:1/16 e5:1/16 f5:1/8 g5:1/8") == [
        "1:begin", "", "1:end 2:backward hook", "1:begin", "1:end",
    ]


def test_a_quaver_rest_ends_the_group() -> None:
    marks = beamed("a5:1/16 r:1/8 b5:1/16 c6:1/16 d6:1/16")
    assert marks[0] == "" and marks[2] == ""
    assert marks[3:] == ["1:begin 2:begin", "1:end 2:end"]


def test_three_quavers_over_the_beat_are_one_group_in_four_four() -> None:
    """A 4/4 bar beams quavers by the half measure, so a run can cross a beat."""
    assert beamed("r:1/2 r:1/8 a2:1/8 a2:1/8 a2:1/8", "1/1") == [
        "", "", "1:begin", "1:continue", "1:end",
    ]


def test_quavers_do_not_merge_across_the_middle_of_the_bar() -> None:
    marks = beamed("c5:1/8 c5:1/8 c5:1/8 c5:1/8 c5:1/8 c5:1/8 c5:1/8 c5:1/8", "1/1")
    assert marks == ["1:begin", "1:continue", "1:continue", "1:end"] * 2


def test_semiquavers_group_by_the_crotchet_even_in_four_four() -> None:
    """Twelve semiquavers filling three beats are three groups, not one."""
    source = " ".join("c5:1/16" for _ in range(12))
    marks = beamed(source + " r:1/4", "1/1")
    assert marks[:4] == ["1:begin 2:begin", "1:continue 2:continue",
                         "1:continue 2:continue", "1:end 2:end"]
    assert marks[4] == "1:begin 2:begin"
    assert marks[11] == "1:end 2:end"


def test_eight_semiquavers_in_two_four_are_two_groups() -> None:
    marks = beamed(" ".join("c5:1/16" for _ in range(8)))
    assert marks[3] == "1:end 2:end" and marks[4] == "1:begin 2:begin"


def test_a_dotted_quaver_carries_the_beam_and_the_short_notes_hook_on() -> None:
    """A dotted quaver beamed to four 64ths."""
    marks = beamed("a5:3/16 a4:1/64 b4:1/64 c5:1/64 d5:1/64 "
                   "e5:3/16 e5:1/64 f5:1/64 g5:1/64 a5:1/64")
    assert marks[0] == "1:begin"
    assert marks[1] == "1:continue 2:begin 3:begin 4:begin"
    assert marks[4] == "1:end 2:end 3:end 4:end"
    assert marks[5] == "1:begin"


def test_a_tuplet_is_a_group_of_its_own() -> None:
    marks = beamed("c5:1/8 {3:2 d5:1/8 e5:1/8 f5:1/8}")
    assert marks[0] == ""
    assert marks[1:] == ["1:begin", "1:continue", "1:end"]


def test_two_triplets_in_a_row_are_two_groups() -> None:
    """The boundary is the tuplet's mark, not its ratio.

    Consecutive triplets carry the same ratio, so a rule that watched the ratio
    read them as one group and beamed six notes together where the page draws
    two of three. The compact notation marks each group's two ends for this.
    """
    marks = beamed("{3:2 f5:1/8 e5:1/8 d5:1/8} {3:2 c5:1/8 e5:1/8 d5:1/8}")
    assert marks == ["1:begin", "1:continue", "1:end"] * 2


def test_a_tuplet_that_straddles_a_beat_is_still_one_group() -> None:
    """The window does not cut a tuplet: the group runs from mark to mark."""
    marks = beamed("c5:1/8 {3:2 d5:1/8 e5:1/8 f5:1/8} g5:1/8")
    assert marks[1:4] == ["1:begin", "1:continue", "1:end"]
    assert marks[0] == "" and marks[4] == ""


def test_grace_notes_are_beamed_apart_from_the_note_they_lean_on() -> None:
    marks = beamed("c6:1/32g d6:1/32g e6:1/32g a6:1/8 r:1/8 r:1/4")
    assert marks[:3] == ["1:begin 2:begin 3:begin",
                         "1:continue 2:continue 3:continue",
                         "1:end 2:end 3:end"]
    assert marks[3] == "", "the note the graces lean on stands alone"


def test_a_single_grace_note_keeps_its_flag() -> None:
    assert beamed("a2:1/16G a2:1/8 r:1/8 r:1/4")[0] == ""


def test_two_voices_are_grouped_separately() -> None:
    events = voices({1: "d5:1/8 r:1/16 e5:1/16 f5:1/8 g5:1/8",
                     2: "d4:1/8 r:1/8 r:1/8 g3:1/8"}, "t")
    beam_measure(MeasureSpec(number=1, events=events), Fraction(1, 2))
    upper = [event for event in events if event.voice == 1 and event.kind == "note"]
    lower = [event for event in events if event.voice == 2 and event.kind == "note"]
    assert [bool(event.beams) for event in upper] == [True, True, True, True]
    assert [bool(event.beams) for event in lower] == [False, False]


def test_beaming_a_score_clears_the_partial_beams_warning() -> None:
    """Beams are all or nothing, and beaming everything is the way out."""
    score = ScoreSpec(
        title="Beams",
        default_time=TimeSignatureSpec(beats="2", beat_type=4),
        parts=[PartSpec(id="P1", name="Part", measures=[
            MeasureSpec(number=1,
                        events=measure_events("d5:1/8 r:1/16 e5:1/16 f5:1/8 g5:1/8", "m1")),
            MeasureSpec(number=2,
                        events=measure_events("a5:1/16 b5:1/16 c6:1/16 d6:1/16 e6:1/4", "m2")),
        ])],
    )
    events = score.parts[0].measures[0].events
    events[0].beams = list(events[0].beams)
    beamed_notes = beam_score(score)
    assert beamed_notes == 8
    report = validate_score(score, strict_rhythm=True)
    assert report.valid
    assert "PARTIAL_BEAMS" not in {item.code for item in report.warnings}


def test_beaming_follows_a_time_signature_change() -> None:
    score = ScoreSpec(
        title="Beams",
        default_time=TimeSignatureSpec(beats="4", beat_type=4),
        parts=[PartSpec(id="P1", name="Part", measures=[
            MeasureSpec(number=1,
                        events=measure_events("r:1/2 r:1/8 a2:1/8 a2:1/8 a2:1/8", "m1")),
            MeasureSpec(number=2, time=TimeSignatureSpec(beats="2", beat_type=4),
                        events=measure_events("a2:1/8 a2:1/8 a2:1/8 a2:1/8", "m2")),
        ])],
    )
    beam_score(score)
    first = [event for event in score.parts[0].measures[0].events if event.kind == "note"]
    second = [event for event in score.parts[0].measures[1].events]
    # 4/4 merges the half; 2/4 has no half longer than a crotchet, so the four
    # quavers of the second bar are two groups.
    assert [mark.value for event in first for mark in event.beams] == [
        "begin", "continue", "end"]
    assert [mark.value for event in second for mark in event.beams] == [
        "begin", "end", "begin", "end"]


def beamed_in(source: str, beats: str, beat_type: int) -> list[str]:
    """The beams of each note of a measure in a given time signature."""
    time = TimeSignatureSpec(beats=beats, beat_type=beat_type)
    events = measure_events(source, "t")
    beam_measure(MeasureSpec(number=1, events=events), time.duration(), time)
    return [" ".join(f"{mark.number}:{mark.value}" for mark in event.beams)
            for event in events]


def test_six_eight_beams_its_quavers_in_threes() -> None:
    marks = beamed_in(" ".join("c5:1/8" for _ in range(6)), "6", 8)
    assert marks == ["1:begin", "1:continue", "1:end"] * 2


def test_three_four_still_beams_its_quavers_in_pairs() -> None:
    marks = beamed_in(" ".join("c5:1/8" for _ in range(6)), "3", 4)
    assert marks == ["1:begin", "1:end"] * 3


def test_three_eight_is_one_beat_and_one_beam() -> None:
    assert beamed_in("c5:1/8 d5:1/8 e5:1/8", "3", 8) == ["1:begin", "1:continue", "1:end"]


def test_twelve_eight_semiquavers_group_by_the_dotted_crotchet() -> None:
    marks = beamed_in(" ".join("c5:1/16" for _ in range(6)) + " r:3/8 r:3/4", "12", 8)
    assert marks[0] == "1:begin 2:begin" and marks[5] == "1:end 2:end"


def test_an_additive_metre_beams_by_its_own_groups() -> None:
    marks = beamed_in(" ".join("c5:1/8" for _ in range(5)), "3+2", 8)
    assert marks == ["1:begin", "1:continue", "1:end", "1:begin", "1:end"]


def test_beam_score_follows_a_compound_time_signature() -> None:
    events = measure_events(" ".join("c5:1/8" for _ in range(6)), "t")
    score = ScoreSpec(title="t", default_time=TimeSignatureSpec(beats="6", beat_type=8),
                      parts=[PartSpec(id="P1", name="Flute",
                                      measures=[MeasureSpec(number=1, events=events)])])
    beam_score(score)
    assert [event.beams[0].value for event in events] == ["begin", "continue", "end"] * 2
