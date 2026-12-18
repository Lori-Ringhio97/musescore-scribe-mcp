"""A figure the score repeats, marked one way here and another way there."""

from __future__ import annotations

from src.models import MeasureSpec, PartSpec, ScoreSpec
from src.score.figures import figure_shape, figures, odd_ones_out, report
from src.score.notation import measure_events


def part(part_id: str, bars: dict[int, str]) -> PartSpec:
    return PartSpec(
        id=part_id,
        name=part_id,
        measures=[MeasureSpec(number=number,
                              events=measure_events(source, f"{part_id}-m{number}"))
                  for number, source in sorted(bars.items())],
    )


SLURRED = "c5:1/4 d5:1/8( e5:1/8)"
BARE = "c5:1/4 d5:1/8 e5:1/8"


def repeated(*, odd_bar: int = 6, odd_text: str = BARE) -> ScoreSpec:
    """One part playing the same figure seven times, one of them unmarked."""
    bars = {number: (odd_text if number == odd_bar else SLURRED)
            for number in range(1, 8)}
    return ScoreSpec(document_id="d", title="t", parts=[part("fl1", bars)])


def test_the_bar_that_lacks_the_figure_s_slur_is_reported() -> None:
    found = odd_ones_out(repeated())
    assert {item["measure_number"] for item in found} == {6}
    assert {item["category"] for item in found} == {"slurs"}
    assert found[0]["printed_at_all"] == 7


def test_a_figure_marked_alike_every_time_is_not_reported() -> None:
    assert odd_ones_out(repeated(odd_text=SLURRED)) == []


def test_a_figure_printed_too_few_times_says_nothing() -> None:
    """Five printings of a figure is not yet a habit to measure a bar against."""
    bars = {number: (BARE if number == 3 else SLURRED) for number in range(1, 6)}
    score = ScoreSpec(document_id="d", title="t", parts=[part("fl1", bars)])
    assert odd_ones_out(score) == []


def test_a_mark_this_bar_alone_carries_is_not_a_defect() -> None:
    """Only the absence is reported: an engraver varies a repeat on purpose."""
    bars = {number: (SLURRED if number == 4 else BARE) for number in range(1, 8)}
    score = ScoreSpec(document_id="d", title="t", parts=[part("fl1", bars)])
    assert odd_ones_out(score) == []


def test_a_figure_with_no_usual_marking_is_left_alone() -> None:
    """Half slurred and half not is the engraver's business, not a mistake."""
    bars = {number: (SLURRED if number % 2 else BARE) for number in range(1, 9)}
    score = ScoreSpec(document_id="d", title="t", parts=[part("fl1", bars)])
    assert odd_ones_out(score) == []


def test_grace_notes_are_not_part_of_the_shape() -> None:
    """Otherwise a missing acciaccatura makes its own figure and hides itself."""
    with_grace = measure_events("b4:1/16g c5:1/4 d5:1/8 e5:1/8", "g")
    without = measure_events(BARE, "p")
    assert (figure_shape(MeasureSpec(number=1, events=with_grace))
            == figure_shape(MeasureSpec(number=1, events=without)))


def test_a_missing_acciaccatura_is_reported_like_any_other_mark() -> None:
    graced = "b4:1/16g c5:1/4 d5:1/8( e5:1/8)"
    bars = {number: (SLURRED if number == 5 else graced) for number in range(1, 8)}
    score = ScoreSpec(document_id="d", title="t", parts=[part("fl1", bars)])
    found = odd_ones_out(score)
    assert {item["category"] for item in found} == {"graces"}
    assert found[0]["measure_number"] == 5


def test_the_whole_score_is_compared_even_when_the_answer_is_narrowed() -> None:
    """The bars already corrected are the evidence; the answer is the rest."""
    summary = report(repeated(odd_bar=7), first_measure=7)
    assert summary["measures"] == [7]
    assert summary["details"][0]["printed_at_all"] == 7


def test_parts_are_compared_with_each_other_too() -> None:
    """The figure is the score's, not one part's: two staves make six printings."""
    left = part("fl1", {1: SLURRED, 2: SLURRED, 3: SLURRED})
    right = part("fl2", {1: SLURRED, 2: SLURRED, 3: BARE})
    found = odd_ones_out(ScoreSpec(document_id="d", title="t",
                                   parts=[left, right]))
    assert [(item["part_id"], item["measure_number"]) for item in found] == [
        ("fl2", 3), ("fl2", 3)]


def test_a_bar_of_one_note_is_not_a_figure() -> None:
    bars = {number: "c5:1/2" for number in range(1, 9)}
    assert figures(ScoreSpec(document_id="d", title="t",
                             parts=[part("fl1", bars)])) == []
