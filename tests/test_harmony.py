"""Two spellings of one letter sounding at once, across an orchestral page."""

from __future__ import annotations

from fractions import Fraction

from src.models import MeasureSpec, PartSpec, ScoreSpec, TransposeSpec
from src.score.harmony import cross_relations, report, sounding_notes
from src.score.notation import measure_events


def part(part_id: str, bars: dict[int, str], *,
         transpose: TransposeSpec | None = None,
         percussion: bool = False) -> PartSpec:
    return PartSpec(
        id=part_id,
        name=part_id,
        transpose=transpose,
        percussion=percussion,
        measures=[MeasureSpec(number=number,
                              events=measure_events(source, f"{part_id}-m{number}"))
                  for number, source in sorted(bars.items())],
    )


def score(*parts: PartSpec) -> ScoreSpec:
    return ScoreSpec(document_id="d", title="t", parts=list(parts))


def test_one_letter_spelled_two_ways_at_once_is_reported() -> None:
    found = cross_relations(score(part("a", {1: "c5:1/2"}),
                                  part("b", {1: "c#5:1/2"})))
    assert len(found) == 1
    assert found[0]["measure_number"] == 1
    assert found[0]["step"] == "C"
    assert [spelling["pitch"] for spelling in found[0]["spellings"]] == ["C", "C#"]
    assert found[0]["parts"] == ["a", "b"]


def test_both_sides_are_named_with_the_parts_that_carry_them() -> None:
    found = cross_relations(score(part("a", {1: "c5:1/2"}),
                                  part("b", {1: "c5:1/2"}),
                                  part("c", {1: "c#5:1/2"})))
    spellings = {item["pitch"]: item["parts"] for item in found[0]["spellings"]}
    assert spellings == {"C": ["a", "b"], "C#": ["c"]}


def test_the_same_letter_spelled_alike_is_not_a_clash() -> None:
    assert cross_relations(score(part("a", {1: "c5:1/2"}),
                                 part("b", {1: "c4:1/2"}))) == []


def test_notes_that_do_not_overlap_do_not_clash() -> None:
    """C natural then C sharp is a chromatic line, not a contradiction."""
    assert cross_relations(score(part("a", {1: "c5:1/4 r:1/4"}),
                                 part("b", {1: "r:1/4 c#5:1/4"}))) == []


def test_a_passing_clash_is_below_the_window() -> None:
    """A semiquaver crossing a held chord is what least_overlap keeps out."""
    passing = score(part("a", {1: "c5:1/2"}),
                    part("b", {1: "r:1/4 c#5:1/16 d5:3/16"}))
    assert cross_relations(passing) == []
    assert cross_relations(passing, least_overlap=Fraction(1, 16))


def test_a_held_disagreement_is_reported_once() -> None:
    """Parts entering underneath one wrong note do not each raise it again."""
    found = cross_relations(score(part("a", {1: "c5:1/2"}),
                                  part("b", {1: "c#5:1/4 c#5:1/4"})))
    assert len(found) == 1
    assert found[0]["duration"] == "1/2"


def test_the_comparison_is_made_in_concert_pitch() -> None:
    """A horn in F writing G sounds C: against a written C it is no clash."""
    horn = TransposeSpec(diatonic=-4, chromatic=-7)
    assert cross_relations(score(part("a", {1: "c5:1/2"}),
                                 part("horn", {1: "g5:1/2"}, transpose=horn))) == []
    found = cross_relations(score(part("a", {1: "c5:1/2"}),
                                  part("horn", {1: "g#5:1/2"}, transpose=horn)))
    assert len(found) == 1
    assert found[0]["step"] == "C"


def test_sounding_notes_leaves_the_grace_notes_out() -> None:
    """An acciaccatura is foreign to its chord by design."""
    written = part("a", {1: "c#5:1/16g c5:1/2"})
    assert [note.name for note in sounding_notes(written, written.measures[0])] == ["C5"]


def test_a_grace_note_never_raises_a_clash() -> None:
    assert cross_relations(score(part("a", {1: "c5:1/2"}),
                                 part("b", {1: "c#5:1/16g d5:1/2"}))) == []


def test_an_unpitched_part_is_skipped() -> None:
    drums = part("dr", {1: "c5:1/2"}, percussion=True)
    assert cross_relations(score(part("a", {1: "c#5:1/2"}), drums)) == []


def test_a_chord_that_contradicts_itself_is_reported() -> None:
    found = cross_relations(score(part("a", {1: "c5,c#5:1/2"})))
    assert len(found) == 1
    assert found[0]["parts"] == ["a"]


def test_the_report_narrows_to_a_range_of_bars() -> None:
    both = score(part("a", {1: "c5:1/2", 2: "c5:1/2"}),
                 part("b", {1: "c#5:1/2", 2: "c#5:1/2"}))
    assert report(both)["measures"] == [1, 2]
    assert report(both, first_measure=2)["measures"] == [2]
    assert report(both, last_measure=1)["measures"] == [1]
    assert report(both)["clashes"] == 2


def test_a_clash_that_comes_back_later_in_the_bar_is_judged_on_its_own() -> None:
    """A passing C sharp against a held C, then the same two parts at odds for a
    half note: the passing one is below the window, the long one is a clash."""
    found = cross_relations(score(part("a", {1: "c5:1/16 r:3/16 c5:1/2 r:1/4"}),
                                  part("b", {1: "c#5:1/16 d5:3/16 c#5:1/2 r:1/4"})))
    assert [(item["offset"], item["duration"]) for item in found] == [("1/4", "1/2")]
