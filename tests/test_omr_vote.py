"""A draft spelled in a second recogniser's key signatures, system by system."""

from __future__ import annotations

from src.models import EventSpec, KeySignatureSpec, MeasureSpec, PartSpec, PitchSpec, ScoreSpec
from src.omr.vote import take_key_signatures


def _bar(number: int, *, key: int | None = None, new_system: bool = False,
         step: str = "G") -> MeasureSpec:
    return MeasureSpec(
        number=number, key=None if key is None else KeySignatureSpec(fifths=key),
        print_new_system=new_system,
        events=[EventSpec(kind="note", duration="1/1",
                          pitches=[PitchSpec(step=step, octave=4)])])  # type: ignore[arg-type]


def _keys(score: ScoreSpec) -> list[int]:
    current, keys = 0, []
    for measure in score.parts[0].measures:
        if measure.key is not None:
            current = measure.key.fifths
        keys.append(current)
    return keys


def test_a_system_that_keeps_its_key_does_not_inherit_the_one_taken_before_it() -> None:
    """System 1 takes D major from the second draft; system 2 is in C in both drafts
    and must stay in C, not inherit the two sharps with its F printed natural."""
    draft = ScoreSpec(title="draft", parts=[PartSpec(id="P1", name="Part", measures=[
        _bar(1, key=0), _bar(2), _bar(3, new_system=True, step="F"), _bar(4, step="F")])])
    second = ScoreSpec(title="second", parts=[PartSpec(id="P1", name="Part", measures=[
        _bar(1, key=2), _bar(2), _bar(3, key=0, new_system=True, step="F"),
        _bar(4, step="F")])])
    score, changes = take_key_signatures(draft, second)
    assert changes == [{"bar": 1, "read": 0, "taken": 2}]
    assert _keys(score) == [2, 2, 0, 0]
    assert [pitch.alter for measure in score.parts[0].measures[2:]
            for event in measure.events for pitch in event.pitches] == [0, 0]


def test_each_system_that_takes_another_key_is_spelled_from_it() -> None:
    draft = ScoreSpec(title="draft", parts=[PartSpec(id="P1", name="Part", measures=[
        _bar(1, key=0), _bar(2, new_system=True, step="F")])])
    second = ScoreSpec(title="second", parts=[PartSpec(id="P1", name="Part", measures=[
        _bar(1, key=2), _bar(2, new_system=True, step="F")])])
    score, changes = take_key_signatures(draft, second)
    assert _keys(score) == [2, 2]
    assert [change["bar"] for change in changes] == [1, 2]
    # the F of the second system now takes its sharp from the key
    assert score.parts[0].measures[1].events[0].pitches[0].alter == 1
