"""What the importer keeps from a file the writer made: the round trips that lost it."""

from __future__ import annotations

from fractions import Fraction

from src.models import (
    ClefSpec,
    DirectionSpec,
    FiguredBassItemSpec,
    FiguredBassSpec,
    MeasureSpec,
    PartSpec,
    PitchSpec,
    ScoreSpec,
)
from src.score.entry import notation_patch
from src.score.musicxml import score_to_musicxml
from src.score.musicxml_import import (
    fingerprint_differences,
    score_from_musicxml,
    structural_fingerprint,
)
from src.score.notation import measure_content
from src.score.validator import validate_score
from tests.conftest import build_score, note, rest


def _one_part(measures: list[MeasureSpec], **part: object) -> ScoreSpec:
    return ScoreSpec(title="T", parts=[PartSpec(id="P1", name="Flute", measures=measures,
                                                **part)])  # type: ignore[arg-type]


def _round_trip(score: ScoreSpec) -> ScoreSpec:
    return score_from_musicxml(score_to_musicxml(score))


def test_a_chord_tied_on_its_first_note_stays_tied_on_that_note_only() -> None:
    chord = note("a", "C", 5, duration="1/1")
    chord.pitches = [PitchSpec(step="C", octave=5, ties=["start"]), PitchSpec(step="E", octave=5)]
    arrival = note("b", "C", 5, duration="1/1")
    arrival.pitches = [PitchSpec(step="C", octave=5, ties=["stop"]), PitchSpec(step="F", octave=5)]
    score = _one_part([MeasureSpec(number=1, events=[chord]),
                       MeasureSpec(number=2, events=[arrival])])
    back = _round_trip(score)
    first = back.parts[0].measures[0].events[0]
    second = back.parts[0].measures[1].events[0]
    assert first.ties == [] and [p.ties for p in first.pitches] == [["start"], []]
    assert second.ties == [] and [p.ties for p in second.pitches] == [["stop"], []]
    # a tie every note of the chord carries is still the event's own
    both = note("c", "C", 5, duration="1/1")
    both.pitches = [PitchSpec(step="C", octave=5), PitchSpec(step="E", octave=5)]
    both.ties = ["start"]
    held = note("d", "C", 5, duration="1/1")
    held.pitches = [PitchSpec(step="C", octave=5), PitchSpec(step="E", octave=5)]
    held.ties = ["stop"]
    again = _round_trip(_one_part([MeasureSpec(number=1, events=[both]),
                                   MeasureSpec(number=2, events=[held])]))
    event = again.parts[0].measures[0].events[0]
    assert event.ties == ["start"] and all(not p.ties for p in event.pitches)


def _pickup_score() -> ScoreSpec:
    score = build_score(instruments=["flute"], measures=3, document_id="upbeat")
    first, second, last = score.parts[0].measures
    first.actual_duration = "1/4"
    first.implicit = True
    first.events = [note("u", "G", 5, duration="1/4")]
    second.events = [note("m", "C", 6, duration="1/1")]
    last.events = [note("e", "C", 5, duration="1/1")]
    return score


def test_an_imported_upbeat_keeps_its_length() -> None:
    back = _round_trip(_pickup_score())
    upbeat = back.parts[0].measures[0]
    assert upbeat.implicit and upbeat.actual_duration == "1/4"
    # the writer gives it back as a short bar, not padded out to 4/4
    xml = score_to_musicxml(back)
    first_bar = xml.split("</measure>")[0]
    assert "<forward>" not in first_bar
    # a strict check reads it as a bar of one beat, not a bar with three missing
    assert validate_score(back, strict_rhythm=True).valid
    # and the bar is entered as one beat long
    patch = notation_patch(back, "P1-flute", {"1": "a5:1/4"}, expected_revision=None,
                           dry_run=True)
    assert len(patch.operations) == 1


def test_the_final_bar_line_still_comes_and_goes_with_an_upbeat() -> None:
    score = _pickup_score()
    xml = score_to_musicxml(score)
    last_bar = xml.split("<measure")[-1]
    assert "<bar-style>light-heavy</bar-style>" in last_bar
    back = score_from_musicxml(xml)
    assert back.parts[0].measures[-1].barlines == []
    assert back.parts[0].measures[0].actual_duration == "1/4"
    assert back.parts[0].measures[1].actual_duration is None


def test_a_clef_changed_inside_a_bar_keeps_its_place_and_the_bar_its_opening_clef() -> None:
    measure = MeasureSpec(number=1, clefs=[ClefSpec(sign="G", line=2),
                                           ClefSpec(sign="F", line=4, offset="1/2")],
                          events=[note("a", "C", 5, duration="1/2"),
                                  note("b", "C", 3, offset="1/2", duration="1/2")])
    back = _round_trip(_one_part([measure]))
    clefs = [(clef.sign, clef.offset) for clef in back.parts[0].measures[0].clefs]
    assert clefs == [("G", None), ("F", "1/2")]
    assert [(clef.sign, clef.offset) for clef in back.parts[0].default_clefs] == [("G", None)]


def test_a_tempo_heading_with_a_shown_mark_comes_back_as_one_tempo() -> None:
    measure = MeasureSpec(number=1, directions=[
        DirectionSpec(id="t", kind="tempo", value="Moderato", bpm=100, system="only-top")],
        events=[note("a", "C", 5, duration="1/1")])
    directions = _round_trip(_one_part([measure])).parts[0].measures[0].directions
    assert [(d.kind, d.value, d.bpm, d.system) for d in directions] == [
        ("tempo", "Moderato", 100.0, "only-top")]


def test_words_and_rehearsal_marks_keep_their_look() -> None:
    measure = MeasureSpec(number=1, directions=[
        DirectionSpec(id="w", kind="words", value="Fine", enclosure="rectangle",
                      font_style="italic", font_weight="bold", size=12),
        DirectionSpec(id="r", kind="rehearsal", value="A", enclosure="circle")],
        events=[note("a", "C", 5, duration="1/1")])
    directions = {d.kind: d for d in _round_trip(_one_part([measure])).parts[0].measures[0].directions}
    words = directions["words"]
    assert (words.enclosure, words.font_style, words.font_weight, words.size) == (
        "rectangle", "italic", "bold", 12)
    assert directions["rehearsal"].enclosure == "circle"


def test_grace_notes_from_the_notation_round_trip_without_differences() -> None:
    events, _ = measure_content("d5:1/8G e5:1/2 r:1/2", "m1")
    score = build_score(instruments=["flute"], measures=1, document_id="grace")
    score.parts[0].measures[0].events = events
    back = _round_trip(score)
    differences = fingerprint_differences(structural_fingerprint(score),
                                          structural_fingerprint(back))
    assert not [item for item in differences if ".events" in item["path"]]


def test_figured_bass_keeps_where_it_stands_and_its_staff() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="figures")
    measure = score.parts[0].measures[0]
    measure.events = [note("rh", "C", 5, duration="1/1"),
                      note("lh1", "C", 3, duration="1/2", staff=2),
                      note("lh2", "G", 2, offset="1/2", duration="1/2", staff=2)]
    measure.figured_bass = [
        FiguredBassSpec(id="f1", offset="0/1", staff=2,
                        figures=[FiguredBassItemSpec(figure_number="6")]),
        FiguredBassSpec(id="f2", offset="1/2", staff=2,
                        figures=[FiguredBassItemSpec(figure_number="5")]),
        FiguredBassSpec(id="f3", offset="3/4", staff=2,
                        figures=[FiguredBassItemSpec(figure_number="4")]),
    ]
    figures = _round_trip(score).parts[0].measures[0].figured_bass
    assert [(f.figures[0].figure_number, f.offset, f.staff) for f in figures] == [
        ("6", "0/1", 2), ("5", "1/2", 2), ("4", "3/4", 2)]
    # two figures under one note: the first says how long it lasts
    assert Fraction(figures[1].duration or "0") == Fraction(1, 4)


def test_an_empty_upbeat_fingerprints_as_the_rest_the_writer_gives_it() -> None:
    score = _pickup_score()
    score.parts[0].measures[0].events = []
    back = _round_trip(score)
    differences = fingerprint_differences(structural_fingerprint(score),
                                          structural_fingerprint(back))
    assert not [item for item in differences if "measures[0]" in item["path"]]
    assert back.parts[0].measures[0].events[0].duration == "1/4"
    assert rest("r", duration="1/4").duration == "1/4"
