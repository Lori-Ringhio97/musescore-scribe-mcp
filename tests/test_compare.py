"""Two versions of a score compared note by note."""

from __future__ import annotations

from src.models import MeasureSpec, PartSpec, ScoreSpec
from src.score.compare import compare
from src.score.notation import measure_events


def score(*bars: str, name: str = "Flute", parts: list[tuple[str, list[str]]] | None = None
          ) -> ScoreSpec:
    def part(pid: str, pname: str, lines) -> PartSpec:
        return PartSpec(id=pid, name=pname, measures=[
            MeasureSpec(number=n, events=measure_events(line, f"{pid}m{n}"))
            for n, line in enumerate(lines, 1)])
    if parts is None:
        parts = [(name, list(bars))]
    return ScoreSpec(document_id="s", title="s",
                     parts=[part(f"P{i}", pname, lines) for i, (pname, lines) in
                            enumerate(parts, 1)])


def kinds(result) -> list[tuple[str, str]]:
    return [(change["kind"], change["bar"] or change["bar_in_second"])
            for change in result["changes"]]


def test_the_same_score_is_identical() -> None:
    a = score("c5:1/4 d5:1/4 e5:1/2", "f5:1/1")
    assert compare(a, a)["identical"] is True


def test_a_wrong_note_is_a_pitch_change_with_its_interval() -> None:
    result = compare(score("c5:1/4 d5:1/4 e5:1/2"), score("c5:1/4 f5:1/4 e5:1/2"))
    [change] = result["changes"]
    assert (change["kind"], change["interval"], change["first"], change["second"]) == \
        ("PITCH", 3, "d5:1/4", "f5:1/4")


def test_the_same_sound_spelled_otherwise_is_a_spelling_change() -> None:
    result = compare(score("g#4:1/2 r:1/2"), score("a_4:1/2 r:1/2"))
    assert kinds(result) == [("SPELLING", "1")]


def test_a_changed_length_is_a_duration_change() -> None:
    result = compare(score("c5:1/2 r:1/2"), score("c5:3/4 r:1/4"))
    assert [change["kind"] for change in result["changes"]][0] == "DURATION"


def test_a_missing_bar_is_one_difference_not_a_shift() -> None:
    first = score("c5:1/1", "d5:1/1", "e5:1/1", "f5:1/1")
    second = score("c5:1/1", "e5:1/1", "f5:1/1")
    assert kinds(compare(first, second)) == [("BAR_MISSING", "2")]


def test_a_run_of_corrected_pitches_in_repeated_bars_stays_bar_for_bar() -> None:
    # A passage of one-note bars, every pitch of a run moved a step: the bars
    # are the same bars corrected, not some missing and others inserted,
    # however well a corrected bar matches a later one.
    mine = ["f4:1/2", "b4:1/2", "e5:1/2", "c5:1/2", *["g5:1/2"] * 4, *["g4:1/2"] * 6,
            "c5:1/2", "f4:1/2", "c5:1/2", "c5:1/2", "f4:1/2", "f4:1/2", "b4:1/2", "f4:1/2",
            "b4:1/2", "g4:1/2", "b4:1/2", "c5:1/2", "f4:1/2", "f4:1/2"]
    corrected = ["f4:1/2", "b4:1/2", "e5:1/2", "b4:1/2", *["f5:1/2"] * 4, *["f4:1/2"] * 6,
                 "b4:1/2", "f4:1/2", "b4:1/2", "b4:1/2", "f4:1/2", "f4:1/2", "b4:1/2",
                 "f4:1/2", "b4:1/2", "f4:1/2", "b4:1/2", "b4:1/2", "f4:1/2", "f4:1/2"]
    result = compare(score(*mine), score(*corrected))
    assert set(result["counts"]) == {"PITCH"}
    assert [change["bar"] for change in result["changes"]] == \
        [change["bar_in_second"] for change in result["changes"]]
    assert result["counts"]["PITCH"] == sum(a != b for a, b in zip(mine, corrected, strict=True))


def test_ties_and_marks_are_compared_apart_from_the_notes() -> None:
    result = compare(score("c5:1/2~ c5:1/2+", "d5:1/1"),
                     score("c5:1/2 c5:1/2", "d5:1/1!"))
    assert [change["kind"] for change in result["changes"]] == ["TIE", "TIE", "MARKS"]
    assert compare(score("d5:1/1"), score("d5:1/1!"), include_marks=False)["identical"]


def test_a_wrong_transposition_is_reported_as_one_run() -> None:
    first = score("c5:1/4 d5:1/4 e5:1/4 f5:1/4", "g5:1/4 a5:1/4 b5:1/4 c6:1/4")
    second = score("f5:1/4 g5:1/4 a5:1/4 b_5:1/4", "c6:1/4 d6:1/4 e6:1/4 f6:1/4")
    result = compare(first, second)
    assert result["counts"] == {"PITCH": 8}
    [run] = result["runs"]
    assert (run["kind"], run["interval"], run["count"], run["from_bar"], run["to_bar"]) == \
        ("PITCH", 5, 8, "1", "2")


def test_parts_are_paired_by_name_whatever_their_order() -> None:
    first = score(parts=[("Oboe", ["c5:1/1"]), ("Flute", ["e5:1/1"])])
    second = score(parts=[("Flute", ["e5:1/1"]), ("Oboe", ["d5:1/1"])])
    result = compare(first, second)
    assert [(c["part"], c["kind"]) for c in result["changes"]] == [("Oboe", "PITCH")]
    assert result["parts_compared"] == [{"first": "Oboe", "second": "Oboe"},
                                        {"first": "Flute", "second": "Flute"}]


def test_the_range_and_the_parts_narrow_the_report() -> None:
    first = score("c5:1/1", "d5:1/1", "e5:1/1")
    second = score("c#5:1/1", "d#5:1/1", "e5:1/1")
    assert kinds(compare(first, second, start=2)) == [("PITCH", "2")]
    assert compare(first, second, parts=["Oboe"])["total_changes"] == 0


def test_a_mark_moved_inside_its_bar_is_a_difference() -> None:
    """An ff moved from the downbeat to the second eighth, a hairpin that now
    starts on beat two: the bar is the same, the place is not."""
    from src.models import DirectionSpec
    first, second = score("c5:1/2 d5:1/2"), score("c5:1/2 d5:1/2")
    first.parts[0].measures[0].directions = [DirectionSpec(kind="dynamic", value="ff")]
    second.parts[0].measures[0].directions = [
        DirectionSpec(kind="dynamic", value="ff", offset="1/8")]
    [change] = compare(first, second)["changes"]
    assert (change["kind"], change["first"], change["second"]) == (
        "DIRECTION", ["dynamic:ff"], ["dynamic:ff@1/8"])


def test_dynamics_words_repeats_and_endings_are_compared_by_bar() -> None:
    from src.models import BarlineSpec, DirectionSpec
    from src.models.score import EndingSpec, RepeatSpec
    first, second = score("c5:1/1", "d5:1/1", "e5:1/1"), score("c5:1/1", "d5:1/1", "e5:1/1")
    first.parts[0].measures[0].directions = [DirectionSpec(kind="words", value="pf")]
    second.parts[0].measures[0].directions = [DirectionSpec(kind="dynamic", value="ff")]
    second.parts[0].measures[1].barlines = [
        BarlineSpec(location="left", ending=EndingSpec(number="1", type="start")),
        BarlineSpec(location="right", style="light-heavy",
                    repeat=RepeatSpec(direction="backward"),
                    ending=EndingSpec(number="1", type="stop"))]
    result = compare(first, second)
    assert kinds(result) == [("DIRECTION", "1"), ("BARLINE", "2")]
    direction, barline = result["changes"]
    assert (direction["first"], direction["second"]) == (["words:pf"], ["dynamic:ff"])
    assert barline["second"] == ["ending 1:start", "ending 1:stop", "repeat:backward"]
    assert compare(first, second, include_marks=False)["identical"]


def test_a_bar_only_the_second_has_is_reported_only_inside_the_range() -> None:
    first = score("c5:1/1", "d5:1/1", "e5:1/1")
    second = score("c5:1/1", "d5:1/1", "e5:1/1", "f5:1/1")
    assert kinds(compare(first, second)) == [("BAR_EXTRA", "4")]
    assert kinds(compare(first, second, start=1, end=2)) == []
    assert kinds(compare(first, second, start=4)) == [("BAR_EXTRA", "4")]
