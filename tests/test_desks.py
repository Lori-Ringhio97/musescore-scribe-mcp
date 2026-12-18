"""Parts that play the same figure and are not marked alike."""

from __future__ import annotations

from src.models import MeasureSpec, PartSpec, ScoreSpec
from src.score.desks import desks, disagreements, report
from src.score.notation import measure_events


def part(part_id: str, source: str, *, number: int = 1) -> PartSpec:
    return PartSpec(
        id=part_id,
        name=part_id,
        measures=[MeasureSpec(number=number,
                              events=measure_events(source, f"{part_id}-m"))],
    )


def score(*parts: PartSpec) -> ScoreSpec:
    return ScoreSpec(document_id="d", title="t", parts=list(parts))


def test_parts_sharing_a_rhythm_form_a_desk() -> None:
    """Pitch is deliberately not compared: parts double at the octave."""
    found = desks(score(
        part("fl1", "c5:1/4 d5:1/8 e5:1/8"),
        part("fl2", "c4:1/4 d4:1/8 e4:1/8"),
        part("ob1", "a4:1/4 b4:1/8 c5:1/8"),
    ))
    assert len(found) == 1
    assert sorted(found[0].part_ids) == ["fl1", "fl2", "ob1"]


def test_a_different_rhythm_is_a_different_desk() -> None:
    found = desks(score(
        part("fl1", "c5:1/4 d5:1/8 e5:1/8"),
        part("fl2", "c4:1/4 d4:1/4"),
    ))
    assert found == []


def test_the_part_that_lacks_the_desk_s_slur_is_reported() -> None:
    """The asymmetry is the signal, and it is the shape a missed mark takes."""
    found = disagreements(score(
        part("fl1", "c5:1/4 d5:1/8( e5:1/8)"),
        part("fl2", "c4:1/4 d4:1/8( e4:1/8)"),
        part("ob1", "a4:1/4 b4:1/8( c5:1/8)"),
        part("ob2", "a4:1/4 b4:1/8 c5:1/8"),
    ))
    assert len(found) == 1
    missing = found[0].missing()
    assert {item["category"] for item in missing} == {"slurs"}
    assert all(item["missing_from"] == ["ob2"] for item in missing)


def test_a_desk_marked_alike_is_not_reported() -> None:
    assert disagreements(score(
        part("fl1", "c5:1/4 d5:1/8( e5:1/8)"),
        part("fl2", "c4:1/4 d4:1/8( e4:1/8)"),
        part("ob1", "a4:1/4 b4:1/8( c5:1/8)"),
    )) == []


def test_a_mark_the_whole_desk_lacks_is_invisible() -> None:
    """The honest limit of the check, and worth a test of its own.

    A reader who misses a slur usually misses it on the staff they read it
    from and on every staff they copy it to, and a desk that agrees on nothing
    agrees. This check finds the odd one out; it does not find a mark that is
    absent from all of them.
    """
    assert disagreements(score(
        part("fl1", "c5:1/4 d5:1/8 e5:1/8"),
        part("fl2", "c4:1/4 d4:1/8 e4:1/8"),
        part("ob1", "a4:1/4 b4:1/8 c5:1/8"),
    )) == []


def test_two_parts_are_not_enough_by_default() -> None:
    """Three staves agreeing is evidence; one staff against one is a coin toss."""
    assert disagreements(score(
        part("fl1", "c5:1/4 d5:1/8( e5:1/8)"),
        part("fl2", "c4:1/4 d4:1/8 e4:1/8"),
    )) == []


def test_a_bar_of_one_long_note_says_too_little_to_compare() -> None:
    assert desks(score(
        part("fl1", "c5:1/2"),
        part("fl2", "c4:1/2"),
        part("timp", "a2:1/2"),
    )) == []


def test_the_report_lists_the_bars_to_look_at() -> None:
    summary = report(score(
        part("fl1", "c5:1/4 d5:1/8_ e5:1/8"),
        part("fl2", "c4:1/4 d4:1/8_ e4:1/8"),
        part("ob1", "a4:1/4 b4:1/8_ c5:1/8"),
        part("ob2", "a4:1/4 b4:1/8 c5:1/8"),
    ))
    assert summary["measures"] == [1]
    assert summary["disagreements"] == 1
    assert summary["details"][0]["missing"][0]["category"] == "articulations"
