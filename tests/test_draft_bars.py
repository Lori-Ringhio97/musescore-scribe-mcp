"""Bars of a recogniser's draft that do not add up: repaired where one reading fits.

Every draft here is built in the test, a bar at a time, the way a recogniser
might have misread it.
"""

from __future__ import annotations

from fractions import Fraction

from src.models import (
    BeamSpec,
    DirectionSpec,
    EventSpec,
    MeasureSpec,
    PartSpec,
    ScoreSpec,
    TimeSignatureSpec,
)
from src.models.score import parse_fraction
from src.omr.draft_bars import (
    Stretch,
    _regrouped_beams,
    drop_padding,
    rebar,
    repair_draft,
    repair_rhythm,
    stretches_by_break,
    writable,
)
from src.score.musicxml import score_to_musicxml
from src.score.notation import measure_events
from src.score.validator import validate_score


def _draft(bars: list[str], *, time: str = "4/4", breaks: tuple[int, ...] = (),
           pages: tuple[int, ...] = ()) -> ScoreSpec:
    beats, beat_type = time.split("/")
    return ScoreSpec(
        document_id="draft", title="draft",
        default_time=TimeSignatureSpec(beats=beats, beat_type=int(beat_type)),
        parts=[PartSpec(id="P1", name="Flute", measures=[
            MeasureSpec(number=number, events=measure_events(line, f"m{number}"),
                        print_new_system=number in breaks, print_new_page=number in pages)
            for number, line in enumerate(bars, 1)])])


def _rhythm(score: ScoreSpec, number: int) -> list[tuple[str, str, int, str | None]]:
    """A bar's notes as (pitch or 'r', duration, dots, tuplet) in order."""
    measure = score.parts[0].measures[number - 1]
    return [(f"{event.pitches[0].step}{event.pitches[0].octave}" if event.pitches else "r",
             event.duration, event.dots,
             f"{event.tuplet.actual_notes}:{event.tuplet.normal_notes}" if event.tuplet else None)
            for event in sorted(measure.events, key=lambda item: parse_fraction(item.offset))]


def _errors(score: ScoreSpec) -> list[str]:
    return [issue["code"] for issue in validate_score(score).as_dict()["errors"]]


# -- the rhythm of one bar -------------------------------------------------------------------
def test_a_short_bar_is_left_short_unless_asked() -> None:
    draft = _draft(["c5:3/4", "c5:1/4 d5:3/8", "c5:3/4"], time="6/8")
    fixed, report = repair_rhythm(draft)
    assert fixed.parts[0].measures == draft.parts[0].measures
    assert report.still_wrong[0]["reason"] == "holds 5/8 where the bar is 3/4"
    fixed, report = repair_rhythm(draft, short=True)
    assert _rhythm(fixed, 2) == [("C5", "3/8", 1, None), ("D5", "3/8", 1, None)]
    (doubt,) = report.repaired
    assert (doubt["bar"], doubt["voice"], doubt["kind"]) == (2, 1, "dot")
    assert "quarter C5 at 0" in doubt["assumed"] and "dot the draft missed" in doubt["assumed"]


def test_two_changes_are_tried_only_when_asked() -> None:
    draft = _draft(["c5:1/2", "c5:3/8 d5:3/8", "c5:1/2"], time="2/4")
    assert repair_rhythm(draft)[1].repaired == []
    fixed, report = repair_rhythm(draft, most=2)
    assert _rhythm(fixed, 2) == [("C5", "1/4", 0, None), ("D5", "1/4", 0, None)]
    assert report.repaired[0]["kind"] == "undot+undot"


def test_an_invented_dot_makes_an_over_full_bar_a_document() -> None:
    draft = _draft(["c5:3/4", "c5:1/2 d5:3/8", "c5:3/4"], time="3/4")
    assert "EVENT_OUTSIDE_MEASURE" in _errors(draft)
    fixed, report = repair_rhythm(draft)
    assert _rhythm(fixed, 2) == [("C5", "1/2", 0, None), ("D5", "1/4", 0, None)]
    assert report.repaired[0]["kind"] == "undot"
    assert _errors(fixed) == []


def test_a_note_to_halve_is_listed_not_made_unless_asked() -> None:
    draft = _draft(["c5:1/2", "c5:1/2 d5:1/4", "c5:1/2"], time="2/4")
    fixed, report = repair_rhythm(draft)
    assert fixed.parts[0].measures == draft.parts[0].measures
    assert report.repaired == []
    (wrong,) = report.still_wrong
    assert "not made unless asked" in wrong["reason"]
    assert "half C5 at 0" in wrong["reason"] and "half the value" in wrong["reason"]
    fixed, report = repair_rhythm(draft, not_made=frozenset())
    assert _rhythm(fixed, 2) == [("C5", "1/4", 0, None), ("D5", "1/4", 0, None)]
    assert report.repaired[0]["kind"] == "halve"


def test_three_plain_notes_become_the_triplet_that_fits() -> None:
    draft = _draft(["c5:1/2", "c5:3/16 d5:1/16 e5:1/8 f5:1/8 g5:1/8", "c5:1/2"], time="2/4")
    fixed, report = repair_rhythm(draft)
    assert _rhythm(fixed, 2)[2:] == [("E5", "1/12", 0, "3:2"), ("F5", "1/12", 0, "3:2"),
                                     ("G5", "1/12", 0, "3:2")]
    marks = [[mark.type for mark in event.tuplet_marks]
             for event in fixed.parts[0].measures[1].events]
    assert marks[2:] == [["start"], [], ["stop"]]
    assert report.repaired[0]["kind"] == "triplet"
    assert _errors(fixed) == []
    score_to_musicxml(fixed)


def test_an_extra_rest_is_dropped() -> None:
    draft = _draft(["c5:1/1", "c5:1/2 r:1/8 d5:1/2", "c5:1/1"])
    fixed, report = repair_rhythm(draft)
    assert _rhythm(fixed, 2) == [("C5", "1/2", 0, None), ("D5", "1/2", 0, None)]
    assert report.repaired[0]["kind"] == "drop_rest"


def test_two_readings_that_fit_alike_are_not_guessed() -> None:
    draft = _draft(["c5:1/1", "c5:1/2 d5:1/2 e5:1/4", "c5:1/1"])
    fixed, report = repair_rhythm(draft)
    assert fixed.parts[0].measures[1] == draft.parts[0].measures[1]
    (wrong,) = report.still_wrong
    assert wrong["bar"] == 2 and "2 readings fill it with 1 change" in wrong["reason"]
    assert report.as_dict()["still_wrong"] == 1 and report.repaired == []


def test_an_upbeat_is_left_short() -> None:
    draft = _draft(["c5:1/4", "c5:1/1", "c5:1/2 d5:1/4", "c5:1/1"])
    fixed, report = repair_rhythm(draft, short=True)
    assert fixed.parts[0].measures[0] == draft.parts[0].measures[0]
    assert [wrong["bar"] for wrong in report.still_wrong] == [3]


def test_a_bar_rest_fills_its_bar() -> None:
    draft = _draft(["c5:3/4", "c5:3/4", "c5:3/4"], time="3/4")
    untyped = EventSpec(kind="rest", duration="1/4", notated_duration=None)
    whole = EventSpec(kind="rest", duration="1/1", notated_duration="1/1")
    draft.parts[0].measures[0].events = [untyped]
    draft.parts[0].measures[1].events = [whole]
    fixed, report = repair_rhythm(draft)
    assert [_rhythm(fixed, number) for number in (1, 2)] == [[("r", "3/4", 0, None)]] * 2
    assert [doubt["kind"] for doubt in report.repaired] == ["bar_rest", "bar_rest"]


def test_a_system_that_holds_another_metre_throughout_is_not_forced_into_it() -> None:
    draft = _draft(["c5:1/1"] * 4, time="3/4")
    fixed, report = repair_rhythm(draft)
    assert fixed.parts[0].measures == draft.parts[0].measures
    assert len(report.still_wrong) == 4
    assert all("time signature, not the notes" in wrong["reason"]
               for wrong in report.still_wrong)


def test_marks_move_with_their_notes() -> None:
    draft = _draft(["c5:3/4", "c5:1/2 d5:3/8", "c5:3/4"], time="3/4")
    draft.parts[0].measures[1].directions = [
        DirectionSpec(kind="dynamic", value="p", offset="1/2")]
    fixed, _ = repair_rhythm(draft)
    assert fixed.parts[0].measures[1].directions[0].offset == "1/2"


def test_padding_is_left_out_and_the_draft_can_be_written() -> None:
    draft = _draft(["c5:1/1", "c5:1/2 d5:1/4", "c5:1/1"])
    padding = EventSpec(kind="rest", offset="3/4", duration="5/8", print_object=False)
    draft.parts[0].measures[1].events.append(padding)
    empty = EventSpec(kind="rest", duration="1/2", print_object=False)
    draft.parts[0].measures[2].events = [empty]
    cleaned, report = drop_padding(draft)
    assert all(event.print_object for event in cleaned.parts[0].measures[1].events)
    assert [doubt["kind"] for doubt in report.repaired] == ["padding"]
    (hidden,) = cleaned.parts[0].measures[2].events
    assert (hidden.print_object, hidden.duration) == (False, "1/1")
    score_to_musicxml(writable(draft))


def test_divisions_grow_to_hold_every_value() -> None:
    draft = _draft(["c5:1/1", "c5:1/2 d5:1/4 e5:1/8 f5:1/8", "c5:1/1"])
    draft.divisions = 1
    assert writable(draft).divisions == 2
    score_to_musicxml(writable(draft))


def test_a_repaired_beam_group_is_closed_around_a_longer_note() -> None:
    events = measure_events("c5:1/8 d5:1/4 e5:1/8 f5:1/8", "m")
    for event, value in zip(events, ("begin", None, "continue", "end"), strict=True):
        event.beams = [BeamSpec(number=1, value=value)] if value else []
    regrouped = _regrouped_beams(events)
    assert [[beam.value for beam in event.beams] for event in regrouped] == [
        [], [], ["begin"], ["end"]]


# -- the bars, against the page --------------------------------------------------------------
def test_a_bar_holding_two_is_split_where_the_page_shows_a_bar_line() -> None:
    draft = _draft(["c5:1/1", "d5:1/2 e5:1/2 f5:1/1", "g5:1/1"])
    fixed, report = rebar(draft, [Stretch(0, 3, 4, "page 1")])
    assert [len(measure.events) for measure in fixed.parts[0].measures] == [1, 2, 1, 1]
    assert [measure.number for measure in fixed.parts[0].measures] == [1, 2, 3, 4]
    assert _rhythm(fixed, 3) == [("F5", "1/1", 0, None)]
    (doubt,) = report.rebarred
    assert doubt["bars"] == [1, 2, 3, 4] and doubt["draft_bars"] == [1, 2, 3]
    assert "split" in doubt["assumed"]
    assert _errors(fixed) == []


def test_two_short_bars_that_make_one_are_joined() -> None:
    draft = _draft(["c5:1/1", "d5:1/4 e5:1/4", "f5:1/2", "g5:1/1"])
    fixed, report = rebar(draft, [Stretch(0, 4, 3, "page 1")])
    assert _rhythm(fixed, 2) == [("D5", "1/4", 0, None), ("E5", "1/4", 0, None),
                                 ("F5", "1/2", 0, None)]
    assert "joined" in report.rebarred[0]["assumed"]


def test_a_stretch_is_cut_by_duration_when_its_bars_hold_the_pages_count() -> None:
    draft = _draft(["c5:1/1", "d5:1/2 e5:1/2 f5:1/2", "g5:1/2 a5:1/2 b5:1/2"])
    fixed, report = rebar(draft, [Stretch(0, 3, 4, "page 1")])
    assert [[note[0] for note in _rhythm(fixed, number)] for number in (1, 2, 3, 4)] == [
        ["C5"], ["D5", "E5"], ["F5", "G5"], ["A5", "B5"]]
    assert "divided by duration" in report.rebarred[0]["assumed"]


def test_no_bar_is_cut_through_a_note() -> None:
    draft = _draft(["c5:1/1", "d5:1/2 e5:1/1 f5:1/2", "g5:1/1"])
    fixed, report = rebar(draft, [Stretch(0, 3, 4, "page 1")])
    assert fixed == draft and report.rebarred == []


def test_more_bars_that_could_be_split_than_the_page_asks_for_are_not_guessed() -> None:
    draft = _draft(["c5:1/1 d5:1/1", "e5:1/1 f5:1/1"])
    fixed, report = rebar(draft, [Stretch(0, 2, 3, "page 1")])
    assert fixed == draft and report.rebarred == []


def test_stretches_follow_the_systems_when_the_draft_marks_them() -> None:
    draft = _draft(["c5:1/1"] * 5, breaks=(3,))
    assert stretches_by_break(draft, [[2, 3]], systems=True) == [
        Stretch(0, 2, 2, "page 1, system 1"), Stretch(2, 3, 3, "page 1, system 2")]
    assert stretches_by_break(draft, [[2, 0, 4]], systems=True) == [
        Stretch(0, 2, 2, "page 1, system 1"), Stretch(2, 3, 4, "page 1, system 2")]
    assert stretches_by_break(draft, [[1, 1, 1]], systems=True) == [Stretch(0, 5, 3, "page 1")]
    paged = _draft(["c5:1/1"] * 5, pages=(4,))
    assert stretches_by_break(paged, [[3], [2]], systems=False) == [
        Stretch(0, 3, 3, "page 1"), Stretch(3, 2, 2, "page 2")]


def test_a_draft_is_re_barred_and_then_repaired() -> None:
    draft = _draft(["c5:1/1", "d5:1/2 e5:1/2 f5:1/2 g5:3/8", "c5:1/1"])
    fixed, report = repair_draft(draft, [Stretch(0, 3, 4, "page 1")])
    assert report.rebarred == [] and _errors(fixed) != []
    draft = _draft(["c5:1/1", "d5:1/2 e5:1/2 f5:1/2 g5:1/2", "c5:1/1 r:1/8", "a5:1/1"])
    fixed, report = repair_draft(draft, [Stretch(0, 4, 5, "page 1")])
    assert len(report.rebarred) == 1 and report.repaired[0]["kind"] == "drop_rest"
    assert report.repaired[0]["bar"] == 4
    assert _errors(fixed) == []
    assert sum(len(measure.events) for measure in fixed.parts[0].measures) == 7
    assert Fraction(fixed.parts[0].measures[3].events[0].duration) == 1
