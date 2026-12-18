"""A measure written back in the notation reads in again as the same measure."""

from __future__ import annotations

import pytest

from src.score.notation import (
    NotationError,
    format_voice,
    measure_content,
    measure_events,
)

LINES = [
    ("d5:3/8 e5:1/8 f5:1/2", 0),
    ("{3:2 e6:1/8 d6:1/8 e6:1/8} d6:1/8( c#6:1/8)", 0),
    ("{3:2 c5:1/8 d5:1/8 e5:1/8} {3:2 f5:1/8 g5:1/8 a5:1/8} b5:1/4", 0),
    ("e4,c5~:3/8 f4,c5+:1/8 r:1/2", 0),
    ("g4:3/4~ g4:1/8+F r:1/8", 0),
    ("bn4:1/4 b4:1/4 e4:1/4% a4:1/4", -3),        # a natural against three flats
    ("f#4:1/4 fn4:1/4 c5:1/2!>", 2),
    ("c#5:1/16G d5:1/4 r:1/4 x:1/4 x@tambourine.hit:1/4", 0),
    ("e5:1/32H=open-diamond r:1/32 r:1/16 r:1/8 r:1/4 c5:1/2T", 0),
    ("[Cm7] c4:1/2 [F7/A] a3:1/4 [Bb] b_3:1/4", 0),
]


def _same(first, second) -> None:
    def shape(events):
        return [event.model_dump(exclude={"id"}) for event in events]
    assert shape(first) == shape(second)


@pytest.mark.parametrize(("line", "key"), LINES)
def test_a_measure_reads_back_as_itself(line: str, key: int) -> None:
    events, chords = measure_content(line, "a", key_fifths=key)
    text, omitted = format_voice(events, key_fifths=key, harmonies=chords)
    assert omitted == []
    again, chords_again = measure_content(text, "b", key_fifths=key)
    _same(events, again)
    assert [c.model_dump(exclude={"id"}) for c in chords] == \
        [c.model_dump(exclude={"id"}) for c in chords_again]


def test_the_key_decides_what_is_written() -> None:
    events = measure_events("e_4:1/4 b_4:1/4 a_4:1/4 an4:1/4", "k")
    assert format_voice(events, key_fifths=-3)[0] == "e4:1/4 b4:1/4 a4:1/4 an4:1/4"
    assert format_voice(events)[0] == "e_4:1/4 b_4:1/4 a_4:1/4 a4:1/4"


def test_what_the_notation_cannot_say_is_listed() -> None:
    [event] = measure_events("c5:1/4", "m")
    event.ornaments = ["mordent"]
    event.cue = True
    _, omitted = format_voice([event])
    assert omitted == ["m-001: ornament mordent", "m-001: cue size"]


def test_chord_symbols_are_read_with_their_kind() -> None:
    _, chords = measure_content("[F#m7b5/C#] c4:1/4 [Ebmaj7] e_4:1/4 [Gsus4] g4:1/2", "c")
    assert [(c.root_step, c.root_alter, c.kind, c.bass_step, c.bass_alter, c.offset)
            for c in chords] == [("F", 1, "half-diminished", "C", 1, "0/1"),
                                 ("E", -1, "major-seventh", None, 0, "1/4"),
                                 ("G", 0, "suspended-fourth", None, 0, "1/2")]


def test_a_chord_symbol_is_not_dropped_by_the_events_only_reader() -> None:
    with pytest.raises(NotationError, match="chord symbols"):
        measure_events("[C] c4:1/1", "c")


def test_a_score_is_read_back_bar_by_bar_with_its_keys() -> None:
    from src.instruments import PartTemplate
    from src.models.score import KeySignatureSpec
    from src.score.initializer import build_initialized_score
    from src.score.notation import score_notation, voices

    score = build_initialized_score(title="t", measures=2, key_fifths=-3, key_is_written=True,
                                    parts=[PartTemplate(instrument="baritone-saxophone")],
                                    time_signature="2/4")
    first, second = score.parts[0].measures
    first.events = voices({1: "e_4:1/4u r:1/4", 2: "c4:1/2"}, "m1", key_fifths=-3)
    second.key = KeySignatureSpec(fifths=0)
    second.events = measure_events("e4:1/2", "m2")
    [part] = score_notation(score)
    assert part["measures"][0] == {"number": 1, "key_fifths": -3,
                                   "voices": {"1": "e4:1/4 r:1/4", "2": "c4:1/2"}}
    assert part["measures"][1] == {"number": 2, "key_fifths": 0, "voices": {"1": "e4:1/2"}}
    [with_stems] = score_notation(score, end=1, stems=True)
    assert with_stems["measures"][0]["voices"]["1"] == "e4:1/4u r:1/4"
