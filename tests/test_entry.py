"""Measures entered as compact notation become one checked patch."""

from __future__ import annotations

import pytest

from src.models import DirectionSpec
from src.models.score import KeySignatureSpec, TimeSignatureSpec
from src.score.entry import EntryError, notation_patch, written_keys
from tests.conftest import build_score


def _score():
    score = build_score(instruments=["flute"], measures=6, time_signature="2/4")
    part = score.parts[0]
    part.measures[0].key = KeySignatureSpec(fifths=2)
    part.measures[3].key = KeySignatureSpec(fifths=-1)
    part.measures[4].time = TimeSignatureSpec(beats="3", beat_type=4)
    part.measures[1].directions = [DirectionSpec(id="d1", kind="dynamic", value="mf")]
    return score, part.id


def _entered(score, part_id, measures):
    patch = notation_patch(score, part_id, measures, expected_revision=score.revision)
    return {operation.measure.number: operation.measure for operation in patch.operations}


def test_each_bar_is_read_in_the_key_the_part_prints_there() -> None:
    score, part_id = _score()
    entered = _entered(score, part_id, {"2": "f5:1/4 c5:1/4", "4": "b4:1/4 e4:1/4"})
    two = [pitch.alter for event in entered[2].events for pitch in event.pitches]
    four = [pitch.alter for event in entered[4].events for pitch in event.pitches]
    assert two == [1, 1]          # F sharp and C sharp in two sharps
    assert four == [-1, 0]        # B flat in one flat
    assert written_keys(score, part_id)[5] == (-1, written_keys(score, part_id)[5][1])


def test_a_bar_keeps_its_marks_and_a_range_enters_a_run_of_bars() -> None:
    score, part_id = _score()
    entered = _entered(score, part_id, {"1-3": "r:1/2"})
    assert sorted(entered) == [1, 2, 3]
    assert [direction.value for direction in entered[2].directions] == ["mf"]
    assert entered[1].key is not None and entered[1].key.fifths == 2


def test_voices_are_keyed_as_get_score_notation_writes_them() -> None:
    score, part_id = _score()
    entered = _entered(score, part_id, {"6": {"1": "d5:3/4", "2": "a4:1/4 r:1/2"}})
    assert [(event.voice, event.duration) for event in entered[6].events] == [
        (1, "3/4"), (2, "1/4"), (2, "1/2")]


def test_every_bar_that_does_not_add_up_is_listed_and_nothing_is_entered() -> None:
    score, part_id = _score()
    with pytest.raises(EntryError) as raised:
        notation_patch(score, part_id, {"1": "d5:1/4", "2": "d5:1/2", "5": "d5:1/2",
                                        "3": "q5:1/4 r:1/4", "9": "r:1/2"},
                       expected_revision=score.revision)
    problems = {problem["measure"]: problem for problem in raised.value.problems}
    assert sorted(problems) == [1, 3, 5, 9]
    assert problems[1]["short_by"] == "1/4"
    assert problems[5]["expected"] == "3/4"          # the 3/4 bar
    assert "cannot read" in problems[3]["problem"]
    assert "9" in problems[9]["problem"]


def test_a_bar_entered_twice_or_a_staff_the_part_lacks_is_refused() -> None:
    score, part_id = _score()
    with pytest.raises(EntryError) as raised:
        notation_patch(score, part_id, {"1-2": "r:1/2", "2": "r:1/2", "3": {"2.1": "r:1/2"}},
                       expected_revision=score.revision)
    assert {problem["measure"] for problem in raised.value.problems} == {2, 3}
    with pytest.raises(ValueError, match="no part"):
        notation_patch(score, "nobody", {"1": "r:1/2"}, expected_revision=1)


def test_a_stroke_on_a_one_line_staff_is_on_the_line() -> None:
    """The kit's positions are for five lines: a cymbal's is four ledger lines up."""
    from src.models.score import StaffSpec
    from src.score.normalize import resolve_percussion_events
    from src.score.notation import measure_events

    score = build_score(instruments=["cymbals"], measures=1)
    part = score.parts[0]
    part.staff_details = [StaffSpec(number=1, lines=1, staff_type="percussion")]
    part.measures[0].events = measure_events("x@cymbals.crash:1/1", "c-")
    resolve_percussion_events(score)
    stroke = part.measures[0].events[0].unpitched
    assert stroke is not None and (stroke.display_step, stroke.display_octave) == ("E", 4)
