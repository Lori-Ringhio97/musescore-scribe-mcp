"""A passage and its restatement, and the notes where the two disagree."""

from __future__ import annotations

from src.models import MeasureSpec, PartSpec, ScoreSpec
from src.score.notation import measure_events
from src.score.reprises import report, reprises

BARS = ["c5:1/4 d5:1/8 e5:1/8", "f5:1/4 e5:1/8 d5:1/8",
        "g5:1/4 a5:1/8 b5:1/8", "c6:1/2"]


def part(part_id: str, bars: dict[int, str]) -> PartSpec:
    return PartSpec(
        id=part_id,
        name=part_id,
        measures=[MeasureSpec(number=number,
                              events=measure_events(source, f"{part_id}-m{number}"))
                  for number, source in sorted(bars.items())],
    )


def stated_twice(*, change: dict[int, str] | None = None,
                 parts: int = 3, gap: int = 20) -> ScoreSpec:
    """The same four bars at 1-4 and again ``gap`` bars later, with rests between."""
    change = change or {}
    built = []
    for index in range(parts):
        bars = {}
        for offset, source in enumerate(BARS):
            bars[1 + offset] = source
            bars[1 + gap + offset] = change.get(1 + gap + offset, source) \
                if index == 0 else source
        for number in range(5, 1 + gap):
            bars[number] = "r:1/2"
        built.append(part(f"p{index}", bars))
    return ScoreSpec(document_id="d", title="t", parts=built)


def test_a_passage_stated_twice_alike_reports_nothing() -> None:
    assert reprises(stated_twice()) == []


def test_one_note_changed_in_the_restatement_is_reported() -> None:
    found = reprises(stated_twice(change={22: "f5:1/4 e5:1/8 c5:1/8"}))
    assert len(found) == 1
    assert found[0].first == 1 and found[0].second == 21
    assert [(d["measure_number"], d["restated_at"], d["part_id"])
            for d in found[0].differences] == [(2, 22, "p0")]


def test_the_disagreement_names_both_readings() -> None:
    found = reprises(stated_twice(change={22: "f5:1/4 e5:1/8 c5:1/8"}))
    difference = found[0].differences[0]
    assert difference["pitches"] == "F5 E5 D5"
    assert difference["restated_pitches"] == "F5 E5 C5"


def test_a_part_that_was_rescored_gives_no_evidence() -> None:
    """A part whose rhythm changed in the reprise is not compared at all."""
    found = reprises(stated_twice(change={22: "f5:1/2"}))
    assert found == [] or all(d["part_id"] != "p0" for d in found[0].differences)


def test_a_sequence_is_not_a_restatement() -> None:
    """The same rhythm a fourth higher agrees about nothing and is dropped."""
    higher = ["f5:1/4 g5:1/8 a5:1/8", "b_5:1/4 a5:1/8 g5:1/8",
              "c6:1/4 d6:1/8 e6:1/8", "f6:1/2"]
    bars = {}
    for offset, source in enumerate(BARS):
        bars[1 + offset] = source
        bars[21 + offset] = higher[offset]
    for number in range(5, 21):
        bars[number] = "r:1/2"
    score = ScoreSpec(document_id="d", title="t",
                      parts=[part(f"p{i}", bars) for i in range(3)])
    assert reprises(score) == []


def test_a_passage_is_not_compared_with_a_shifted_copy_of_itself() -> None:
    """An ostinato matches its own neighbour, and that is not a restatement.

    Twelve bars of one figure pair with themselves at every offset. Only the
    pairings that clear the music they repeat are restatements; the rest are
    the same bars read twice, and the one line moving above them would come
    back as a disagreement in every bar.
    """
    bars = {number: "c5:1/4 d5:1/8 e5:1/8" for number in range(1, 13)}
    bars[7] = "c5:1/4 d5:1/8 f5:1/8"
    score = ScoreSpec(document_id="d", title="t",
                      parts=[part(f"p{i}", bars) for i in range(3)])
    assert all(entry.second - entry.first >= entry.length
               for entry in reprises(score))


def test_a_passage_shorter_than_the_least_run_is_not_a_passage() -> None:
    score = stated_twice(change={22: "f5:1/4 e5:1/8 c5:1/8"})
    assert reprises(score, least_run=5) == []
    assert reprises(score, least_run=4)


def test_the_report_counts_passages_and_disagreements() -> None:
    out = report(stated_twice(change={22: "f5:1/4 e5:1/8 c5:1/8"}))
    assert out["reprises"] == 1
    assert out["differences"] == 1
    assert out["passages"][0]["first_measure"] == 1
    assert out["passages"][0]["restated_at"] == 21
    assert out["passages"][0]["measures"] == 4
    assert out["passages"][0]["agreement"] > 0.9


def test_silence_is_not_agreement() -> None:
    """Two thirds of an orchestra rests; a resting part matches a resting part.

    Counting those makes any two bars whose accompaniment shares a rhythm look
    like a restatement, so an unrelated passage many bars later would be reported
    as one.
    """
    played = ["c5:1/4 d5:1/8 e5:1/8", "f5:1/4 e5:1/8 d5:1/8",
              "g5:1/4 a5:1/8 b5:1/8", "c6:1/4 b5:1/8 a5:1/8"]
    other = ["g5:1/4 f5:1/8 e5:1/8", "d5:1/4 c5:1/8 b4:1/8",
             "a5:1/4 g5:1/8 f5:1/8", "e5:1/4 d5:1/8 c5:1/8"]
    silent = {number: "r:1/2" for number in range(1, 25)}
    voice, quiet = {}, dict(silent)
    for offset in range(4):
        voice[1 + offset] = played[offset]
        voice[21 + offset] = other[offset]
    for number in range(5, 21):
        voice[number] = "r:1/2"
    score = ScoreSpec(document_id="d", title="t",
                      parts=[part("melody", voice)]
                      + [part(f"resting{i}", quiet) for i in range(8)])
    assert reprises(score) == []


def test_a_restatement_a_semitone_lower_is_a_second_reading() -> None:
    """A chorus stated again a semitone down disagrees in every note with the
    first and is still the same music: the note that does not move with the
    rest is the one to look at, and what it should have been is named."""
    lower = ["b4:1/4 c#5:1/8 d#5:1/8", "e5:1/4 d#5:1/8 c#5:1/8",
             "f#5:1/4 g#5:1/8 a#5:1/8", "b5:1/2"]
    wrong = dict(enumerate(lower))
    wrong[1] = "e5:1/4 d#5:1/8 c5:1/8"           # the sharp missed
    built = []
    for index in range(3):
        bars = {}
        for offset, source in enumerate(BARS):
            bars[1 + offset] = source
            bars[21 + offset] = (wrong if index == 0 else dict(enumerate(lower)))[offset]
        for number in range(5, 21):
            bars[number] = "r:1/2"
        built.append(part(f"p{index}", bars))
    out = report(ScoreSpec(document_id="d", title="t", parts=built))
    assert out["reprises"] == 1
    passage = out["passages"][0]
    assert passage["transposed"] == "a minor second down"
    assert passage["transposed_semitones"] == -1
    [difference] = passage["differences"]
    assert (difference["measure_number"], difference["restated_at"]) == (2, 22)
    assert difference["restated_pitches"] == "E5 D#5 C5"
    assert difference["expected_pitches"] == "E5 D#5 C#5"


def test_an_interval_is_named_for_a_reader() -> None:
    from src.score.reprises import describe, shift

    assert describe((0, 0)) == "at its own pitch"
    assert describe((3, 5)) == "a perfect fourth up"
    assert describe((-2, -3)) == "a minor third down"
    assert describe((7, 12)) == "a perfect unison and 1 octave up"
    assert shift(((("C", 0, 5),),), ((("B", -1, 4),),)) == (-1, -2)
    assert shift(((("C", 0, 5), ("E", 0, 5)),), ((("D", 0, 5), ("F", 0, 5)),)) is None


def test_an_accent_in_one_statement_only_is_reported_as_a_mark() -> None:
    """The notes agree; the marks do not - one of the two readings missed it."""
    found = reprises(stated_twice(change={22: "f5:1/4> e5:1/8 d5:1/8"}))
    assert len(found) == 1 and found[0].differences == []
    assert [(d["measure_number"], d["restated_at"], d["offset"], d["marks"],
             d["restated_marks"]) for d in found[0].mark_differences] == [
        (2, 22, "0", [], ["accent"])]
    summary = report(stated_twice(change={22: "f5:1/4> e5:1/8 d5:1/8"}))
    assert summary["mark_differences"] == 1 and summary["differences"] == 0
