"""Tests for the compact measure notation.

The notation exists so that a bar can be reviewed against the page it came
from, which means the cases worth testing are the ones where a reading can be
wrong and still look right: an unmarked letter in a sharp key, a tuplet whose
written value is not its sounding value, a grace note that must take no time
from the bar, and a bar that does not add up.
"""

from __future__ import annotations

import asyncio
from fractions import Fraction

import pytest

from src.score.notation import (
    DslError,
    NotationError,
    key_alter,
    measure_events,
    parse_pitch,
    voices,
)


def events(source: str, **kwargs):
    return measure_events(source, "m1", **kwargs)


def offsets(items) -> list[Fraction]:
    return [Fraction(item.offset) for item in items]


def durations(items) -> list[Fraction]:
    return [Fraction(item.duration) for item in items]


# ------------------------------------------------------------------- pitches
def test_pitch_letter_octave_and_accidentals() -> None:
    assert (parse_pitch("d5").step, parse_pitch("d5").octave) == ("D", 5)
    assert parse_pitch("d#5").alter == 1
    assert parse_pitch("e_5").alter == -1
    assert parse_pitch("d##5").alter == 2
    assert parse_pitch("e__5").alter == -2
    assert parse_pitch("fn4").alter == 0


@pytest.mark.parametrize(("written", "meant"), [
    ("e-4", "e_4"), ("eb4", "e_4"), ("Bb3", "b_3"), ("ebb3", "e__3"), ("e--4", "e__4")])
def test_a_flat_written_as_a_lead_sheet_writes_it_is_explained(written, meant) -> None:
    # "e-4" reads as E in octave -4, which pydantic used to refuse with a bare
    # validation error; the message now says what to write.
    with pytest.raises(DslError, match=f"a flat is written with an underscore: {meant}"):
        parse_pitch(written)


def test_an_octave_outside_minus_one_to_nine_is_a_notation_error() -> None:
    with pytest.raises(DslError, match="octaves run from -1 to 9"):
        parse_pitch("c-2")
    assert parse_pitch("c-1").octave == -1
    with pytest.raises(DslError, match="a pitch is a letter, an accidental"):
        parse_pitch("h4")


def test_key_signature_applies_to_unmarked_letters() -> None:
    """The error this prevents is audible and invisible on the page."""
    assert key_alter("F", 2) == 1
    assert key_alter("C", 2) == 1
    assert key_alter("G", 2) == 0
    assert key_alter("B", -2) == -1
    assert parse_pitch("f5", key_fifths=2).alter == 1
    assert parse_pitch("fn5", key_fifths=2).alter == 0
    assert parse_pitch("f#5", key_fifths=2).alter == 1
    assert parse_pitch("b4", key_fifths=-2).alter == -1


def test_key_fifths_reaches_the_events() -> None:
    marked, unmarked = events("f#5:1/4 f5:1/4", key_fifths=2)
    assert marked.pitches[0].alter == unmarked.pitches[0].alter == 1


# ------------------------------------------------------------------ durations
def test_offsets_accumulate_and_dots_live_in_the_fraction() -> None:
    bar = events("d5:3/8 e5:1/8 f5:1/2")
    assert durations(bar) == [Fraction(3, 8), Fraction(1, 8), Fraction(1, 2)]
    assert offsets(bar) == [Fraction(0), Fraction(3, 8), Fraction(1, 2)]
    assert bar[0].dots == 1
    assert bar[1].dots == 0


def test_rests_and_chords() -> None:
    rest, chord = events("r:1/4 c4,e4,g4:1/4")
    assert rest.kind == "rest" and not rest.pitches
    assert [pitch.step for pitch in chord.pitches] == ["C", "E", "G"]
    assert len(chord.pitches) == 3


def test_unpitched_percussion() -> None:
    (hit,) = events("x:1/4")
    assert hit.kind == "unpitched"
    assert hit.unpitched is not None and hit.unpitched.sound_id is None


def test_a_percussion_note_can_name_its_sound() -> None:
    """One staff, several instruments: which one is struck is part of the note."""
    tambourine, cymbal = events("x@tambourine.hit:1/8 x@cymbals.crash:1/8F")
    assert tambourine.unpitched.sound_id == "tambourine.hit"
    assert cymbal.unpitched.sound_id == "cymbals.crash"
    assert cymbal.fermata == "normal"

    with pytest.raises(NotationError, match="percussion sound"):
        events("x@:1/4")


# -------------------------------------------------------------------- tuplets
def test_tuplet_scales_the_sounding_duration() -> None:
    bar = events("{3:2 e6:1/8 d6:1/8 e6:1/8}")
    assert durations(bar) == [Fraction(1, 12)] * 3
    assert [item.notated_duration for item in bar] == ["1/8"] * 3
    assert offsets(bar) == [Fraction(0), Fraction(1, 12), Fraction(1, 6)]
    # Every note of the group carries the ratio: that is the per-note
    # <time-modification> the exporter writes, and what the group is read from.
    for item in bar:
        assert item.tuplet is not None
        assert (item.tuplet.actual_notes, item.tuplet.normal_notes) == (3, 2)


def test_tuplet_then_plain_notes_keep_the_bar_adding_up() -> None:
    bar = events("{3:2 e6:1/8 d6:1/8 e6:1/8} d6:1/8 c6:1/8")
    assert sum(durations(bar)) == Fraction(1, 2)


# ---------------------------------------------------------------- grace notes
def test_grace_notes_take_no_time_from_the_measure() -> None:
    bar = events("c#5:1/16G d5:1/4")
    grace, main = bar
    assert grace.grace == "acciaccatura"
    assert grace.duration == "1/16"
    assert Fraction(grace.offset) == Fraction(0)
    assert Fraction(main.offset) == Fraction(0)
    assert sum(Fraction(item.duration) for item in bar
               if item.grace is None) == Fraction(1, 4)


def test_unslashed_grace_is_an_appoggiatura() -> None:
    (grace, _) = events("c#5:1/16g d5:1/4")
    assert grace.grace == "appoggiatura"


def test_a_run_of_graces_leans_on_the_following_note() -> None:
    bar = events("a4:1/64g bn4:1/64g c#5:1/64g d5:1/4")
    assert [item.grace for item in bar[:3]] == ["appoggiatura"] * 3
    assert offsets(bar) == [Fraction(0)] * 4


# ---------------------------------------------------------------------- flags
def test_articulations_ornaments_and_fermata() -> None:
    (event,) = events("d5:1/4>!TF")
    assert set(event.articulations) == {"accent", "staccato"}
    assert event.ornaments == ["trill-mark"]
    assert event.fermata == "normal"


def test_ties_and_slurs() -> None:
    start, stop = events("d5:1/4~( e5:1/4+)")
    assert start.ties == ["start"]
    assert stop.ties == ["stop"]
    assert [mark.type for mark in start.slurs] == ["start"]
    assert [mark.type for mark in stop.slurs] == ["stop"]


def test_forced_accidental_and_stems() -> None:
    forced, up, down = events("f5:1/4% g5:1/4u a5:1/4d")
    assert forced.accidental is not None
    assert (up.stem, down.stem) == ("up", "down")


def test_a_forced_accidental_is_a_courtesy_sign() -> None:
    """Cautionary is what makes MuseScore keep it.

    A flat repeated later in the same bar is one MuseScore's rules would not
    print, and its importer drops a plain accidental there. Marked cautionary
    it is kept - and it is written with "no parentheses" so it is drawn plain.
    """
    from src.models import MeasureSpec, PartSpec, ScoreSpec
    from src.score.musicxml import score_to_musicxml

    bar = events("e_4:1/4 f4:1/4 e_4:1/4% r:1/4")
    assert bar[2].accidental == "flat"
    assert bar[2].accidental_cautionary is True
    score = ScoreSpec(document_id="d", title="t", parts=[
        PartSpec(id="P1", name="Tromba", measures=[MeasureSpec(number=1, events=bar)])])
    xml = score_to_musicxml(score)
    assert '<accidental cautionary="yes" parentheses="no">flat</accidental>' in xml


def test_bowings_and_harmonics_are_technical_marks() -> None:
    """A bowing is not an articulation, and a reader looks for it elsewhere."""
    up, down, harmonic = events("d5:1/4v e5:1/4b f5:1/4H")
    assert up.technical == ["up-bow"]
    assert down.technical == ["down-bow"]
    assert harmonic.technical == ["harmonic"]
    assert up.articulations == [] and up.ornaments == []


def test_a_bowing_sits_beside_the_other_flags() -> None:
    (event,) = events("d5:1/4v>T")
    assert event.technical == ["up-bow"]
    assert event.articulations == ["accent"]
    assert event.ornaments == ["trill-mark"]


def test_a_chord_can_tie_one_of_its_notes() -> None:
    """The horn holds its C while the third steps up: one tie, not two."""
    leaves, arrives = events("e4,c5~:3/8 f4,c5+:1/8")
    assert leaves.ties == [] and arrives.ties == []
    assert [pitch.ties for pitch in leaves.pitches] == [[], ["start"]]
    assert [pitch.ties for pitch in arrives.pitches] == [[], ["stop"]]


def test_a_whole_chord_tie_still_belongs_to_the_event() -> None:
    (event,) = events("e4,c5:3/8~")
    assert event.ties == ["start"]
    assert [pitch.ties for pitch in event.pitches] == [[], []]


def test_tremolo() -> None:
    (tremolo,) = events("d5:1/4P")
    assert tremolo.tremolo == 3


def test_unknown_flag_is_not_silently_dropped() -> None:
    """A dropped flag is a mark that was on the page and is not in the score."""
    with pytest.raises(NotationError, match="unknown flag"):
        events("d5:1/4Z")


# --------------------------------------------------------------------- voices
def test_voices_keeps_each_voice_on_its_own_clock() -> None:
    bar = voices({1: "d5:1/4 e5:1/4", 2: "b4:1/2"}, "m1")
    upper = [item for item in bar if item.voice == 1]
    lower = [item for item in bar if item.voice == 2]
    assert offsets(upper) == [Fraction(0), Fraction(1, 4)]
    assert offsets(lower) == [Fraction(0)]
    assert len({item.id for item in bar}) == len(bar)


def test_staff_and_voice_reach_the_events() -> None:
    (event,) = events("d5:1/4", staff=2, voice=3)
    assert (event.staff, event.voice) == (2, 3)


# --------------------------------------------------------------------- errors
@pytest.mark.parametrize("source", [
    "d5",                    # no duration
    "d5:1/4 {3:2 e5:1/8",    # tuplet never closed
    "e5:1/8}",               # tuplet closed but never opened
    "{a:b e5:1/8}",          # tuplet header is not two numbers
    "{3 e5:1/8}",            # tuplet header has no ratio
    "q5:1/4",                # not a letter
    "d5:banana",             # not a duration
    "d5:1/4Z",               # unknown flag
])
def test_bad_notation_is_refused(source: str) -> None:
    with pytest.raises(NotationError):
        events(source)


def test_dsl_error_is_the_same_class() -> None:
    """Callers written before the rename import the old name."""
    assert DslError is NotationError


# ----------------------------------------------------------------- MCP surface
class _Registry:
    def __init__(self) -> None:
        self.tools: dict[str, object] = {}

    def tool(self, *args, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func

        return decorator


@pytest.fixture
def parse_tool():
    from src.tools import setup_notation_tools

    registry = _Registry()
    setup_notation_tools(registry)
    assert set(registry.tools) == {"parse_measure_notation"}
    return registry.tools["parse_measure_notation"]


def call(tool, **kwargs):
    return asyncio.run(tool(**kwargs))


def test_tool_returns_canonical_events(parse_tool) -> None:
    result = call(parse_tool, notation="d5:3/8 e5:1/8", staff=2, voice=2)
    assert result["event_count"] == 2
    assert result["total_duration"] == "1/2"
    first = result["events"][0]
    assert first["kind"] == "note"
    assert first["duration"] == "3/8"
    assert first["staff"] == 2 and first["voice"] == 2
    assert first["pitches"][0]["step"] == "D"
    assert first["notated_duration"] == "1/4"  # the value behind the dot


def test_tool_applies_the_key(parse_tool) -> None:
    result = call(parse_tool, notation="f5:1/4", key_fifths=2)
    assert result["events"][0]["pitches"][0]["alter"] == 1


def test_tool_checks_the_bar_adds_up(parse_tool) -> None:
    full = call(parse_tool, notation="d5:1/4 e5:1/4", expected_duration="2/4")
    assert full["fills_measure"] is True
    assert "short_by" not in full

    short = call(parse_tool, notation="d5:1/4 e5:1/8", expected_duration="2/4")
    assert short["fills_measure"] is False
    assert short["short_by"] == "1/8"


def test_tool_excludes_grace_notes_from_the_total(parse_tool) -> None:
    result = call(parse_tool, notation="c#5:1/16G d5:1/4",
                  expected_duration="1/4")
    assert result["fills_measure"] is True
    assert result["grace_count"] == 1


@pytest.mark.parametrize("kwargs", [
    {"notation": "   "},
    {"notation": "d5:1/4", "voice": 9},
    {"notation": "d5:1/4", "staff": 0},
    {"notation": "d5:1/4", "key_fifths": 9},
    {"notation": "d5:1/4", "expected_duration": "banana"},
    {"notation": "d5:1/4Z"},
    {"notation": "d5:1/4 " * 1000},
])
def test_tool_refuses_bad_input(parse_tool, kwargs) -> None:
    with pytest.raises(ValueError):
        call(parse_tool, **kwargs)


def test_a_notehead_is_named_after_an_equals_sign() -> None:
    """Nineteen heads, so they are named in full rather than given a flag."""
    events = measure_events("e5:1/4=diamond f5:1/4=circle-x g5:1/2", "m")
    assert [event.notehead for event in events] == ["diamond", "circle-x", None]
    assert all(event.notehead_filled is None for event in events)


def test_a_head_can_be_asked_for_open_or_filled() -> None:
    """A reader fills a head by duration, which is wrong for a harmonic.

    An engraved harmonic diamond is hollow whatever the note is worth, so the
    transcription has to be able to say so.
    """
    open_head, filled_head = measure_events(
        "e5:1/32=open-diamond d5:1/32=filled-diamond", "m")
    assert (open_head.notehead, open_head.notehead_filled) == ("diamond", False)
    assert (filled_head.notehead, filled_head.notehead_filled) == ("diamond", True)


def test_a_notehead_does_not_swallow_the_flags_before_it() -> None:
    event = measure_events("e5:1/32H=open-diamond", "m")[0]
    assert event.technical == ["harmonic"]
    assert (event.notehead, event.notehead_filled) == ("diamond", False)


def test_an_unknown_notehead_is_refused() -> None:
    with pytest.raises(NotationError) as caught:
        measure_events("e5:1/4=lozenge", "m")
    assert "lozenge" in str(caught.value)


def test_a_finger_belongs_to_its_note_and_reads_back() -> None:
    from src.score.notation import event_token, measure_events

    events = measure_events("e5^1:1/4 a3^0,e4^(2):1/4 d4^0^(4):1/2", "f")
    assert [[p.fingering for p in e.pitches] for e in events] == [["1"], ["0", "(2)"],
                                                                  ["0 (4)"]]
    assert [event_token(e)[0] for e in events] == ["e5^1:1/4", "a3^0,e4^(2):1/4",
                                                   "d4^0^(4):1/2"]
    with pytest.raises(DslError):
        measure_events("e5^7:1/1", "f")


def test_a_tuplet_without_a_stated_note_type_is_written_back_as_written() -> None:
    from src.models import EventSpec, PitchSpec, SpannerMark, TupletSpec
    from src.score.notation import format_voice

    group = [EventSpec(id=f"t{i}", kind="note", offset=f"{i}/12", duration="1/12",
                       pitches=[PitchSpec(step="C", octave=5)],
                       tuplet=TupletSpec(actual_notes=3, normal_notes=2),
                       tuplet_marks=([SpannerMark(type="start")] if i == 0 else
                                     [SpannerMark(type="stop")] if i == 2 else []))
             for i in range(3)]
    text, _ = format_voice(group)
    assert text == "{3:2 c5:1/8 c5:1/8 c5:1/8}"
    assert [event.duration for event in events(text)] == ["1/12"] * 3


@pytest.mark.parametrize("head, stored", [("inverted-triangle", "inverted triangle"),
                                          ("back-slashed", "back slashed"),
                                          ("open-inverted-triangle", "inverted triangle")])
def test_noteheads_with_a_space_are_written_with_a_hyphen(head: str, stored: str) -> None:
    from src.models import MeasureSpec, PartSpec, ScoreSpec
    from src.score.musicxml import score_to_musicxml
    from src.score.notation import format_voice

    first = events(f"x:1/4={head} r:1/4 r:1/2")
    assert first[0].notehead == stored
    text, omitted = format_voice(first)
    assert not omitted
    assert f"={head}" in text and " " not in text.split()[0]
    assert [(e.notehead, e.notehead_filled) for e in events(text)] == [
        (e.notehead, e.notehead_filled) for e in first]
    score = ScoreSpec(title="T", parts=[PartSpec(
        id="P1", name="Snare", musescore_instrument_id="snare-drum",
        measures=[MeasureSpec(number=1, events=first)])])
    filled = ' filled="no"' if head.startswith("open-") else ""
    assert f"<notehead{filled}>{stored}</notehead>" in score_to_musicxml(score)
