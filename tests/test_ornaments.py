"""The slurs a grace note carries: into its note, and back from a trill."""

from __future__ import annotations

from src.models import MeasureSpec, PartSpec, ScoreSpec, SpannerMark
from src.score.notation import measure_events
from src.score.ornaments import (
    slur_grace_notes,
    slur_grace_runs,
    slur_trill_terminations,
    slur_trill_terminations_in,
)


def measure(source: str) -> MeasureSpec:
    return MeasureSpec(number=1, events=measure_events(source, "m"))


def test_a_grace_note_is_slurred_into_its_note() -> None:
    """That arc is part of what makes the small note an acciaccatura.

    Nothing in the model or the notation adds it, so a transcription that
    enters grace notes by hand loses it on every one of them - quietly, since
    no check a score makes on itself has an opinion about slurs.
    """
    bar = measure("a2:1/16G a2:1/8 r:1/8 r:1/4")
    assert slur_grace_runs(bar) == 1
    grace, note = bar.events[0], bar.events[1]
    assert [(mark.type, mark.number) for mark in grace.slurs] == [("start", 1)]
    assert [(mark.type, mark.number) for mark in note.slurs] == [("stop", 1)]


def test_a_run_of_grace_notes_is_slurred_from_its_first() -> None:
    bar = measure("c6:1/16g d6:1/16g e6:1/16g a6:1/8 r:1/8 r:1/4")
    assert slur_grace_runs(bar) == 1
    marks = [[(m.type, m.number) for m in event.slurs] for event in bar.events]
    assert marks[0] == [("start", 1)]
    assert marks[1] == [] and marks[2] == []
    assert marks[3] == [("stop", 1)]


def test_a_run_that_already_has_a_slur_is_left_alone() -> None:
    bar = measure("c6:1/16g( d6:1/16g a6:1/8) r:1/8 r:1/4")
    assert slur_grace_runs(bar) == 0
    assert len(bar.events[0].slurs) == 1


def test_the_number_chosen_is_free_at_both_ends() -> None:
    """A grace slur must not be mistaken for the end of a phrase slur."""
    bar = measure("a2:1/16G a2:1/8 r:1/8 r:1/4")
    bar.events[1].slurs.append(SpannerMark(type="stop", number=1))
    assert slur_grace_runs(bar) == 1
    assert [(m.type, m.number) for m in bar.events[0].slurs] == [("start", 2)]
    assert ("stop", 2) in [(m.type, m.number) for m in bar.events[1].slurs]


def test_a_grace_note_with_nothing_after_it_is_left_alone() -> None:
    """It leans on the next measure's note, which this cannot reach."""
    bar = measure("r:1/4 r:1/4 a2:1/16G")
    assert slur_grace_runs(bar) == 0
    assert bar.events[-1].slurs == []


def test_a_grace_note_before_a_rest_is_left_alone() -> None:
    bar = measure("a2:1/16G r:1/8 r:1/8 r:1/4")
    assert slur_grace_runs(bar) == 0


def test_the_score_pass_reaches_every_measure() -> None:
    first = measure("a2:1/16G a2:1/8 r:1/8 r:1/4")
    second = measure("b2:1/16G b2:1/8 r:1/8 r:1/4")
    second.number = 2
    score = ScoreSpec(title="G", parts=[
        PartSpec(id="P1", name="P", measures=[first, second])])
    assert slur_grace_notes(score) == 2


def test_a_trill_is_slurred_into_the_notes_that_finish_it() -> None:
    """The run at the end of a bar leans backwards, and the page draws it.

    ``slur_grace_runs`` leaves it alone because it has no note after it; that
    is the case, not an oversight, and it is what a termination looks like.
    """
    bar = measure("d6:1/2T c#6:1/16G c6:1/16G")
    assert slur_trill_terminations(bar) == 1
    trilled, first, second = bar.events
    assert [(mark.type, mark.number) for mark in trilled.slurs] == [("start", 1)]
    assert [(mark.type, mark.number) for mark in first.slurs] == [("stop", 1)]
    assert second.slurs == []


def test_a_run_at_the_end_of_a_bar_after_a_plain_note_is_left_alone() -> None:
    """Only a trill can be finished, so only a trill gets the arc."""
    assert slur_trill_terminations(measure("d6:1/2 c#6:1/16G c6:1/16G")) == 0


def test_a_run_in_the_middle_of_a_bar_is_not_a_termination() -> None:
    """It leans on the note after it, which slur_grace_runs has dealt with."""
    assert slur_trill_terminations(measure("d6:1/4T c#6:1/16G d6:1/4")) == 0


def test_a_bar_of_nothing_but_grace_notes_has_no_note_to_slur_from() -> None:
    assert slur_trill_terminations(measure("c#6:1/16G c6:1/16G")) == 0


def test_a_trill_that_already_opens_a_slur_is_left_alone() -> None:
    bar = measure("d6:1/2T( c#6:1/16G c6:1/16G")
    assert slur_trill_terminations(bar) == 0


def test_the_whole_score_is_swept() -> None:
    bars = [MeasureSpec(number=n,
                        events=measure_events("d6:1/2T c#6:1/16G c6:1/16G",
                                              f"m{n}"))
            for n in (1, 2)]
    score = ScoreSpec(document_id="d", title="t",
                      parts=[PartSpec(id="fl1", name="fl1", measures=bars)])
    assert slur_trill_terminations_in(score) == 2
