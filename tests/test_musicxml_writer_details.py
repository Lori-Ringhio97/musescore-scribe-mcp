"""Writer coverage for the less common canonical constructs."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.models import (
    BarlineSpec,
    BeamSpec,
    ClefSpec,
    DirectionSpec,
    EventSpec,
    FiguredBassItemSpec,
    FiguredBassSpec,
    HarmonySpec,
    KeySignatureSpec,
    LayoutSpec,
    LyricSpec,
    MeasureSpec,
    PageMarginsSpec,
    PartGroupSpec,
    PartSpec,
    PitchSpec,
    RepeatSpec,
    ScoreSpec,
    SpannerMark,
    StaffSpec,
    TimeSignatureSpec,
    TransposeSpec,
    TupletSpec,
    UnpitchedSpec,
)
from src.score.beams import beam_measure
from src.score.musicxml import (
    event_notated_fraction,
    iter_score_events,
    score_to_element,
    score_to_musicxml,
    subset_score,
    write_musicxml,
)
from src.score.musicxml_import import score_from_musicxml
from src.score.notation import measure_events
from tests.conftest import build_score, note, rest, tempo


def body(score) -> ET.Element:
    return ET.fromstring(score_to_musicxml(score).split("\n", 2)[2])


# -------------------------------------------------------------------- header
def test_complete_identification_is_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="hdr")
    score.work_number = "Op. 9"
    score.movement_number = "3"
    score.movement_title = "Finale"
    score.composer = "A"
    score.lyricist = "B"
    score.arranger = "C"
    score.copyright = "Public domain"
    score.source = "Autograph"
    root = body(score)
    assert root.findtext("work/work-number") == "Op. 9"
    assert root.findtext("movement-number") == "3"
    assert root.findtext("movement-title") == "Finale"
    assert root.findtext("identification/rights") == "Public domain"
    assert root.findtext("identification/source") == "Autograph"
    creators = {item.get("type"): item.text for item in root.findall("identification/creator")}
    assert creators == {"composer": "A", "lyricist": "B", "arranger": "C"}
    assert root.findtext(
        "identification/miscellaneous/miscellaneous-field[@name='musescore-mcp-document-id']"
    ) == "hdr"


def test_credits_carry_the_title_and_composer() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="cr")
    score.composer = "Composer"
    credits = [item.findtext("credit-words") for item in body(score).findall("credit")]
    assert credits == ["Test score", "Composer"]


def test_layout_defaults_and_system_distances_are_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="lay")
    score.layout = LayoutSpec(
        tenths=40,
        millimeters=7.0,
        page_height=1600,
        page_width=1200,
        margins=PageMarginsSpec(left=50, right=50, top=60, bottom=60),
        system_distance=110,
        top_system_distance=170,
    )
    defaults = body(score).find("defaults")
    assert defaults is not None
    assert defaults.findtext("scaling/millimeters") == "7.0"
    assert float(defaults.findtext("page-layout/page-height")) == 1600.0
    assert float(defaults.findtext("system-layout/system-distance")) == 110.0
    assert float(defaults.findtext("system-layout/top-system-distance")) == 170.0


def test_layout_can_be_omitted() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="nolay")
    score.layout = None
    assert body(score).find("defaults") is None


def test_group_abbreviation_is_written() -> None:
    score = build_score(instruments=["violin", "viola"], measures=1, document_id="ga")
    score.part_groups = [
        PartGroupSpec(
            id="g1",
            name="Strings",
            abbreviation="Str.",
            part_ids=[part.id for part in score.parts],
        )
    ]
    group = body(score).find("part-list/part-group")
    assert group is not None
    assert group.findtext("group-abbreviation") == "Str."


def test_percussion_part_writes_midi_unpitched() -> None:
    score = build_score(instruments=["snare-drum"], measures=1, document_id="mu")
    midi = body(score).find("part-list/score-part/midi-instrument")
    assert midi is not None
    assert midi.findtext("midi-unpitched") is not None


# ---------------------------------------------------------------- attributes
def test_senza_misura_and_key_cancel_are_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="sm")
    score.default_time = TimeSignatureSpec(beats="4", beat_type=4, senza_misura=True)
    score.parts[0].measures[0].key = KeySignatureSpec(fifths=-2, cancel=3)
    score.parts[0].measures[0].actual_duration = "1/1"
    attributes = body(score).find("part/measure/attributes")
    assert attributes is not None
    assert attributes.find("time/senza-misura") is not None
    assert attributes.findtext("key/cancel") == "3"
    back = score_from_musicxml(score_to_musicxml(score))
    assert back.default_time.senza_misura is True
    assert back.parts[0].measures[0].time is not None
    assert back.parts[0].measures[0].time.senza_misura is True


def test_octave_change_and_double_transposition_are_written() -> None:
    score = build_score(instruments=["bass-clarinet"], measures=1, document_id="dbl")
    score.parts[0].transpose = TransposeSpec(
        diatonic=-1, chromatic=-2, octave_change=-1, double=True
    )
    transpose = body(score).find("part/measure/attributes/transpose")
    assert transpose is not None
    assert transpose.findtext("octave-change") == "-1"
    assert transpose.find("double") is not None


def test_staff_type_and_small_staff_details_are_written() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="stype")
    score.parts[0].staff_details = [
        StaffSpec(number=1, staff_type="percussion", small=True, lines=1),
        StaffSpec(number=2),
    ]
    details = body(score).findall("part/measure/attributes/staff-details")
    assert details[0].findtext("staff-type") == "regular"
    assert details[0].findtext("staff-lines") == "1"
    # a small staff is a <staff-size>, which MuseScore draws at 70 per cent
    size = details[0].find("staff-size")
    assert size is not None and (size.text, size.get("scaling")) == ("70", "70")
    assert details[1].find("staff-size") is None


def test_a_small_drum_staff_is_read_back_as_one() -> None:
    score = build_score(instruments=["snare-drum", "flute"], measures=1, document_id="small")
    drum, flute = score.parts
    drum.staff_details = [StaffSpec(number=1, staff_type="percussion", small=True, lines=1)]
    flute.staff_details = [StaffSpec(number=1, small=True)]
    back = score_from_musicxml(score_to_musicxml(score))
    assert [(item.staff_type, item.small, item.lines)
            for part in back.parts for item in part.staff_details] == [
        ("percussion", True, 1), ("standard", True, 5)]


def test_measure_width_is_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="w")
    score.parts[0].measures[0].width = 123.5
    assert body(score).find("part/measure").get("width") == "123.5"


# ---------------------------------------------------------------- directions
def test_non_standard_dynamic_uses_other_dynamics() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="dyn")
    score.parts[0].measures[0].directions = [
        DirectionSpec(id="d1", kind="dynamic", value="mfff", offset="0/1")
    ]
    dynamics = body(score).find("part/measure/direction/direction-type/dynamics")
    assert dynamics is not None
    assert dynamics.findtext("other-dynamics") == "mfff"


@pytest.mark.parametrize(
    "kind, value, tag",
    [
        ("dashes", "start", "dashes"),
        ("bracket", "start", "bracket"),
        ("pedal", "start", "pedal"),
        ("octave_shift", "down", "octave-shift"),
        ("wedge", "crescendo", "wedge"),
    ],
)
def test_spanning_direction_types_are_written(kind: str, value: str, tag: str) -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="span")
    score.parts[0].measures[0].directions = [
        DirectionSpec(
            id="d1", kind=kind, value=value, offset="0/1", number=2, line_type="dashed", size=15
        )
    ]
    element = body(score).find(f"part/measure/direction/direction-type/{tag}")
    assert element is not None
    assert element.get("type") == value
    assert element.get("number") == "2"


def test_direction_voice_and_offset_are_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="dv")
    score.parts[0].measures[0].directions = [
        DirectionSpec(id="d1", kind="words", value="later", offset="1/2", voice=1)
    ]
    direction = body(score).find("part/measure/direction")
    assert direction is not None
    assert direction.findtext("voice") == "1"
    assert direction.findtext("offset") == "960"


def test_words_direction_carries_font_and_enclosure() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="fw")
    score.parts[0].measures[0].directions = [
        DirectionSpec(
            id="d1",
            kind="words",
            value="Solo",
            offset="0/1",
            font_style="italic",
            font_weight="bold",
            enclosure="rectangle",
        )
    ]
    words = body(score).find("part/measure/direction/direction-type/words")
    assert words is not None
    assert words.get("font-style") == "italic"
    assert words.get("font-weight") == "bold"
    assert words.get("enclosure") == "rectangle"


# --------------------------------------------------------------------- notes
def test_harmony_offset_and_figured_bass_suffix_are_written() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="hf")
    measure = score.parts[0].measures[0]
    measure.harmonies = [HarmonySpec(id="h1", root_step="C", offset="1/4")]
    measure.figured_bass = [
        FiguredBassSpec(
            id="f1",
            offset="1/4",
            duration="1/4",
            figures=[FiguredBassItemSpec(figure_number="6", suffix="slash")],
        )
    ]
    root = body(score)
    assert root.findtext("part/measure/harmony/offset") == "480"
    figured = root.find("part/measure/figured-bass")
    assert figured is not None
    assert figured.findtext("figure/suffix") == "slash"
    assert figured.findtext("duration") == "480"


def test_other_articulations_and_ornaments_are_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="oa")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1",
            kind="note",
            offset="0/1",
            duration="1/1",
            pitches=[PitchSpec(step="C", octave=5)],
            articulations=["bisbigliando"],
            ornaments=["custom-ornament"],
            arpeggiate=True,
            wavy_lines=[SpannerMark(type="start", number=1)],
        )
    ]
    notations = body(score).find("part/measure/note/notations")
    assert notations is not None
    assert notations.findtext("articulations/other-articulation") == "bisbigliando"
    assert notations.findtext("ornaments/other-ornament") == "custom-ornament"
    assert notations.find("arpeggiate") is not None
    assert notations.find("ornaments/wavy-line") is not None


def test_glissando_and_slide_are_distinguished_by_line_type() -> None:
    score = build_score(instruments=["violin"], measures=1, document_id="gl")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1",
            kind="note",
            offset="0/1",
            duration="1/2",
            pitches=[PitchSpec(step="C", octave=5)],
            glissandi=[SpannerMark(type="start", line_type="solid", text="gliss.")],
        ),
        EventSpec(
            id="n2",
            kind="note",
            offset="1/2",
            duration="1/2",
            pitches=[PitchSpec(step="G", octave=5)],
            glissandi=[SpannerMark(type="stop", line_type="wavy")],
        ),
    ]
    root = body(score)
    assert root.find("part/measure/note/notations/slide") is not None
    assert root.find("part/measure/note/notations/glissando") is not None


def test_lyric_elision_and_extend_are_written() -> None:
    score = build_score(instruments=["soprano"], measures=1, document_id="le")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1",
            kind="note",
            offset="0/1",
            duration="1/1",
            pitches=[PitchSpec(step="C", octave=5)],
            lyrics=[
                LyricSpec(text="a_e", number=1, syllabic="single", elision="_", extend="start")
            ],
        )
    ]
    lyric = body(score).find("part/measure/note/lyric")
    assert lyric is not None
    assert lyric.findtext("elision") == "_"
    assert lyric.find("extend").get("type") == "start"
    # MusicXML's order: syllabic, text, (elision, text)*, extend
    assert [(item.tag, item.text) for item in lyric] == [
        ("syllabic", "single"), ("text", "a"), ("elision", "_"), ("text", "e"),
        ("extend", None)]
    back = score_from_musicxml(score_to_musicxml(score)).parts[0].measures[0].events[0]
    assert [(item.text, item.elision) for item in back.lyrics] == [("a_e", "_")]


def test_an_elision_with_one_syllable_still_ends_on_a_text() -> None:
    score = build_score(instruments=["soprano"], measures=1, document_id="le1")
    score.parts[0].measures[0].events = [
        EventSpec(id="n1", kind="note", offset="0/1", duration="1/1",
                  pitches=[PitchSpec(step="C", octave=5)],
                  lyrics=[LyricSpec(text="a", syllabic="begin", elision="\u203f")])]
    lyric = body(score).find("part/measure/note/lyric")
    assert lyric is not None
    assert [item.tag for item in lyric] == ["syllabic", "text", "elision", "text"]


def test_cue_hidden_and_coloured_notes_are_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="cue")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1",
            kind="note",
            offset="0/1",
            duration="1/1",
            pitches=[PitchSpec(step="C", octave=5)],
            cue=True,
            print_object=False,
            color="#FF0000",
            instrument_id="P1-I1",
        )
    ]
    note_el = body(score).find("part/measure/note")
    assert note_el is not None
    assert note_el.get("print-object") == "no"
    assert note_el.get("color") == "#FF0000"
    assert note_el.find("cue") is not None
    assert note_el.find("instrument") is not None


def test_tuplet_normal_type_is_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="tn")
    measure = score.parts[0].measures[0]
    measure.actual_duration = "1/6"
    measure.events = [
        EventSpec(
            id="t1",
            kind="note",
            offset="0/1",
            duration="1/6",
            notated_duration="1/4",
            tuplet=TupletSpec(actual_notes=3, normal_notes=2, normal_type="quarter"),
            pitches=[PitchSpec(step="C", octave=5)],
        )
    ]
    modification = body(score).find("part/measure/note/time-modification")
    assert modification is not None
    assert modification.findtext("normal-type") == "quarter"


def test_barline_fermata_is_written() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="bf")
    score.parts[0].measures[0].barlines = [
        BarlineSpec(location="right", style="light-heavy", fermata="normal")
    ]
    assert body(score).findtext("part/measure/barline/fermata") == "normal"


def test_unpitched_event_instrument_id_is_written() -> None:
    score = build_score(instruments=["percussion"], measures=1, document_id="ui")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="p1",
            kind="unpitched",
            offset="0/1",
            duration="1/1",
            unpitched=UnpitchedSpec(sound_id="percussion.snare", instrument_id="P1-I2"),
        )
    ]
    assert body(score).find("part/measure/note/instrument") is not None


def test_forward_is_written_for_a_late_start() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="fwd")
    score.parts[0].measures[0].events = [note("n1", "C", 5, offset="1/2", duration="1/2")]
    assert body(score).find("part/measure/forward") is not None


# --------------------------------------------------------------- identifiers
def test_xml_identifiers_are_sanitized() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="idsan")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1",
            kind="note",
            offset="0/1",
            duration="1/1",
            pitches=[PitchSpec(step="C", octave=5)],
            instrument_id="9 weird/id",
        )
    ]
    element = body(score).find("part/measure/note/instrument")
    assert element is not None
    identifier = element.get("id")
    assert identifier is not None and identifier.startswith("I-")


# ------------------------------------------------------------------ helpers
def test_event_notated_fraction_handles_dots_and_tuplets() -> None:
    from fractions import Fraction

    plain = EventSpec(
        id="a", kind="note", offset="0/1", duration="1/4",
        pitches=[PitchSpec(step="C", octave=5)],
    )
    assert event_notated_fraction(plain) == Fraction(1, 4)
    dotted = EventSpec(
        id="b", kind="note", offset="0/1", duration="3/8", dots=1,
        pitches=[PitchSpec(step="C", octave=5)],
    )
    assert event_notated_fraction(dotted) == Fraction(1, 4)
    double_dotted = EventSpec(
        id="c", kind="note", offset="0/1", duration="7/16", dots=2,
        pitches=[PitchSpec(step="C", octave=5)],
    )
    assert event_notated_fraction(double_dotted) == Fraction(1, 4)
    tupleted = EventSpec(
        id="d", kind="note", offset="0/1", duration="1/6",
        tuplet=TupletSpec(actual_notes=3, normal_notes=2),
        pitches=[PitchSpec(step="C", octave=5)],
    )
    assert event_notated_fraction(tupleted) == Fraction(1, 4)


def test_iter_score_events_walks_every_part() -> None:
    score = build_score(instruments=["flute", "oboe"], measures=2, document_id="iter")
    score.parts[0].measures[0].events = [note("a", "C", 5, duration="1/1")]
    score.parts[1].measures[1].events = [note("b", "D", 5, duration="1/1")]
    seen = [(part.id, measure.number, event.id) for part, measure, event in iter_score_events(score)]
    assert seen == [
        (score.parts[0].id, 1, "a"),
        (score.parts[1].id, 2, "b"),
    ]


def test_subset_carries_clef_changes_from_before_the_range() -> None:
    score = build_score(instruments=["violoncello"], measures=4, document_id="sc")
    part = score.parts[0]
    part.measures[1].clefs = [ClefSpec(sign="C", line=4, staff=1)]
    for measure in part.measures:
        measure.events = [rest(f"r{measure.number}", offset="0/1", duration="1/1")]
    subset = subset_score(score, 3, 4)
    assert [(item.sign, item.line) for item in subset.parts[0].measures[0].clefs] == [("C", 4)]


def test_write_musicxml_returns_the_target_path(tmp_path: Path) -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="wp")
    target = write_musicxml(score, tmp_path / "out.musicxml")
    assert target.exists()
    assert target.name == "out.musicxml"


def test_non_pretty_output_is_still_parsable() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="np")
    xml = score_to_musicxml(score, pretty=False)
    assert score_from_musicxml(xml).parts[0].id == score.parts[0].id


# ------------------------------------------------------- technical and ties
def test_technical_marks_are_written_as_technical_not_articulations() -> None:
    """A bowing belongs in <technical>; nobody looks for it anywhere else."""
    score = build_score(instruments=["violin"], measures=1, document_id="bow")
    score.parts[0].measures[0].events = [
        EventSpec(id="n1", kind="note", offset="0/1", duration="1/4",
                  pitches=[PitchSpec(step="A", octave=4)],
                  technical=["up-bow"], articulations=["accent"]),
        EventSpec(id="n2", kind="note", offset="1/4", duration="1/4",
                  pitches=[PitchSpec(step="A", octave=4)],
                  technical=["down-bow"]),
        EventSpec(id="n3", kind="note", offset="1/2", duration="1/4",
                  pitches=[PitchSpec(step="A", octave=4)],
                  technical=["harmonic"]),
        EventSpec(id="n4", kind="note", offset="3/4", duration="1/4",
                  pitches=[PitchSpec(step="A", octave=4)],
                  technical=["scordatura"]),
    ]
    notes = body(score).findall(".//note")
    assert notes[0].find("notations/technical/up-bow") is not None
    assert notes[0].find("notations/articulations/accent") is not None
    assert notes[1].find("notations/technical/down-bow") is not None
    # <harmonic> has to say which kind it is, or a reader cannot draw it.
    assert notes[2].find("notations/technical/harmonic/natural") is not None
    other = notes[3].find("notations/technical/other-technical")
    assert other is not None and other.text == "scordatura"


def test_a_chord_can_tie_one_note_and_move_the_others() -> None:
    """The tie belongs to the pitch, so the chord's other notes stay free."""
    score = build_score(instruments=["horn"], measures=2, document_id="tie")
    score.parts[0].measures[0].events = [
        EventSpec(id="c1", kind="note", offset="0/1", duration="1/1",
                  pitches=[PitchSpec(step="E", octave=4),
                           PitchSpec(step="C", octave=5, ties=["start"])])
    ]
    score.parts[0].measures[1].events = [
        EventSpec(id="c2", kind="note", offset="0/1", duration="1/1",
                  pitches=[PitchSpec(step="F", octave=4),
                           PitchSpec(step="C", octave=5, ties=["stop"])])
    ]
    notes = body(score).findall(".//note")
    assert [note.findtext("pitch/step") for note in notes] == ["E", "C", "F", "C"]
    assert notes[0].find("tie") is None
    assert notes[1].find("tie").get("type") == "start"
    assert notes[1].find("notations/tied").get("type") == "start"
    assert notes[2].find("tie") is None
    assert notes[3].find("tie").get("type") == "stop"


def test_an_event_tie_still_reaches_every_note_of_the_chord() -> None:
    score = build_score(instruments=["horn"], measures=1, document_id="tie2")
    score.parts[0].measures[0].events = [
        EventSpec(id="c1", kind="note", offset="0/1", duration="1/1",
                  pitches=[PitchSpec(step="E", octave=4),
                           PitchSpec(step="C", octave=5)],
                  ties=["start"])
    ]
    notes = body(score).findall(".//note")
    assert [note.find("tie").get("type") for note in notes] == ["start", "start"]


def test_technical_and_split_chord_ties_survive_a_roundtrip(tmp_path: Path) -> None:
    """What the writer puts on one note of a chord has to come back on it."""
    score = build_score(instruments=["violin"], measures=2, document_id="rt-tie")
    score.parts[0].measures[0].events = [
        EventSpec(id="c1", kind="note", offset="0/1", duration="1/1",
                  pitches=[PitchSpec(step="E", octave=4),
                           PitchSpec(step="C", octave=5, ties=["start"])],
                  technical=["up-bow"]),
    ]
    score.parts[0].measures[1].events = [
        EventSpec(id="c2", kind="note", offset="0/1", duration="1/1",
                  pitches=[PitchSpec(step="F", octave=4),
                           PitchSpec(step="C", octave=5, ties=["stop"])],
                  technical=["down-bow", "harmonic"]),
    ]
    path = write_musicxml(score, tmp_path / "roundtrip.musicxml")
    back = score_from_musicxml(path.read_text(encoding="utf-8"),
                               document_id="rt-tie")
    first, second = (measure.events[0] for measure in back.parts[0].measures[:2])
    assert first.technical == ["up-bow"]
    assert set(second.technical) == {"down-bow", "harmonic"}
    assert first.ties == [] and second.ties == []
    assert [pitch.ties for pitch in first.pitches] == [[], ["start"]]
    assert [pitch.ties for pitch in second.pitches] == [[], ["stop"]]


def test_a_chord_tied_on_every_note_comes_back_on_the_event(tmp_path: Path) -> None:
    score = build_score(instruments=["violin"], measures=2, document_id="rt-tie2")
    for number, tie in ((0, "start"), (1, "stop")):
        score.parts[0].measures[number].events = [
            EventSpec(id=f"c{number}", kind="note", offset="0/1", duration="1/1",
                      pitches=[PitchSpec(step="E", octave=4),
                               PitchSpec(step="C", octave=5)],
                      ties=[tie])
        ]
    path = write_musicxml(score, tmp_path / "roundtrip2.musicxml")
    back = score_from_musicxml(path.read_text(encoding="utf-8"),
                               document_id="rt-tie2")
    first, second = (measure.events[0] for measure in back.parts[0].measures[:2])
    assert first.ties == ["start"] and second.ties == ["stop"]
    assert all(not pitch.ties for pitch in first.pitches + second.pitches)


def test_a_one_line_percussion_staff_puts_its_notes_on_the_line() -> None:
    """The catalog's lines describe five lines; one line has one position.

    A percussion sound's staff line is the one MuseScore's drumset gives it on
    a five-line drum staff, and on a single line that pair sits well above the
    staff instead of on it. E4 is the pair MuseScore reads as drum line 0 - the
    line itself - and it is what MuseScore writes when it exports a note that
    sits there.
    """
    score = build_score(instruments=["percussion"], measures=1, document_id="ol")
    part = score.parts[0]
    part.staff_details = [StaffSpec(number=1, lines=1, staff_type="percussion")]
    part.measures[0].events = [
        EventSpec(id="p1", kind="unpitched", offset="0/1", duration="1/1",
                  unpitched=UnpitchedSpec(sound_id="tambourine.hit")),
    ]
    unpitched = body(score).find("part/measure/note/unpitched")
    assert unpitched is not None
    assert unpitched.findtext("display-step") == "E"
    assert unpitched.findtext("display-octave") == "4"


def test_a_five_line_percussion_staff_keeps_the_catalog_line() -> None:
    score = build_score(instruments=["percussion"], measures=1, document_id="fl")
    score.parts[0].measures[0].events = [
        EventSpec(id="p1", kind="unpitched", offset="0/1", duration="1/1",
                  unpitched=UnpitchedSpec(sound_id="tambourine.hit")),
    ]
    unpitched = body(score).find("part/measure/note/unpitched")
    assert unpitched is not None
    assert unpitched.findtext("display-step") == "F"
    assert unpitched.findtext("display-octave") == "5"


def test_an_asked_for_display_position_survives_a_one_line_staff() -> None:
    """A caller who names a position means it, whatever the staff carries."""
    score = build_score(instruments=["percussion"], measures=1, document_id="as")
    part = score.parts[0]
    part.staff_details = [StaffSpec(number=1, lines=1, staff_type="percussion")]
    part.measures[0].events = [
        EventSpec(id="p1", kind="unpitched", offset="0/1", duration="1/1",
                  unpitched=UnpitchedSpec(sound_id="tambourine.hit",
                                          display_step="B", display_octave=4)),
    ]
    unpitched = body(score).find("part/measure/note/unpitched")
    assert unpitched is not None
    assert unpitched.findtext("display-step") == "B"


def test_an_open_notehead_is_written_with_the_filled_attribute(tmp_path: Path) -> None:
    """A harmonic diamond is hollow whatever the note is worth.

    MusicXML leaves the fill to the reader by default and a reader fills by
    duration, so the attribute is the only way to keep an engraved open head
    open - and it has to come back on the way in, or a round trip solidifies it.
    """
    score = build_score(instruments=["violin"], measures=1, document_id="nh")
    score.parts[0].measures[0].events = [
        EventSpec(id="n1", kind="note", offset="0/1", duration="1/2",
                  pitches=[PitchSpec(step="E", octave=5)],
                  notehead="diamond", notehead_filled=False),
        EventSpec(id="n2", kind="note", offset="1/2", duration="1/2",
                  pitches=[PitchSpec(step="D", octave=5)],
                  notehead="diamond"),
    ]
    head = body(score).findall("part/measure/note/notehead")
    assert [element.text for element in head] == ["diamond", "diamond"]
    assert head[0].get("filled") == "no"
    assert head[1].get("filled") is None, "unsaid means the reader decides"

    path = write_musicxml(score, tmp_path / "notehead.musicxml")
    back = score_from_musicxml(path.read_text(encoding="utf-8"), document_id="nh")
    first, second = back.parts[0].measures[0].events
    assert (first.notehead, first.notehead_filled) == ("diamond", False)
    assert (second.notehead, second.notehead_filled) == ("diamond", None)


def test_a_system_word_is_written_and_read_back(tmp_path: Path) -> None:
    """A tempo heading belongs to the system, not to the staff it sits on.

    The score prints it once, above the top staff; every player still needs it,
    so a reader that extracts parts has to be told it is a system element -
    otherwise the tempo reaches one part and no other.
    """
    score = build_score(instruments=["flute", "violin"], measures=1,
                        document_id="sys")
    score.parts[0].measures[0].directions = [
        DirectionSpec(kind="words", value="Moderato", placement="above",
                      system="only-top"),
        DirectionSpec(kind="words", value="sul G", placement="above"),
    ]
    written = {
        element.findtext("direction-type/words"): element.get("system")
        for element in body(score).findall("part/measure/direction")
        if element.find("direction-type/words") is not None
    }
    assert written["Moderato"] == "only-top"
    assert written["sul G"] is None, "a part's own word says nothing"

    path = write_musicxml(score, tmp_path / "system.musicxml")
    back = score_from_musicxml(path.read_text(encoding="utf-8"),
                               document_id="sys")
    marks = {mark.value: mark.system
             for mark in back.parts[0].measures[0].directions
             if mark.kind == "words"}
    assert marks == {"Moderato": "only-top", "sul G": None}


def test_the_credit_positions_follow_the_page_the_score_states() -> None:
    """A credit is placed by coordinate, so the coordinate has to be the page's.

    Constants measured on a default A4 page put the title halfway down a score
    that states a taller one - and a reader decides a credit *is* the title by
    how near the top of the page it is, so the wrong y loses the title itself.
    """
    score = build_score(instruments=["flute"], measures=1, document_id="cr")
    score.composer = "A. Composer"
    score.layout = LayoutSpec(page_height=3193.0, page_width=2258.0,
                              margins=PageMarginsSpec(left=107.0, right=86.0,
                                                      top=107.0, bottom=107.0))
    credits = body(score).findall("credit/credit-words")
    title, composer = credits
    assert float(title.get("default-y")) == 3193.0 - 107.0
    assert float(title.get("default-x")) == 2258.0 / 2
    assert float(composer.get("default-x")) == 2258.0 - 86.0
    assert float(composer.get("default-y")) < float(title.get("default-y"))


def _one_part_score(measures: list[MeasureSpec]) -> ScoreSpec:
    return ScoreSpec(
        document_id="doc",
        title="t",
        parts=[PartSpec(id="p1", name="P", measures=measures)],
    )


def test_a_left_barline_is_written_before_the_music() -> None:
    """Where the element sits decides what a reader takes it for.

    A ``<barline>`` written after the notes is the measure's right barline
    whatever its ``location`` says, so a left barline appended at the end is
    dropped - which is how a double bar asked for at the start of a section
    came out as a plain one across a whole score, with nothing in the file or
    the validator to say so.
    """
    measure = MeasureSpec(
        number=1,
        events=[EventSpec(kind="rest", duration="1/1", notated_duration="1/1")],
        barlines=[BarlineSpec(location="left", style="light-light")],
    )
    root = score_to_element(_one_part_score([measure]))
    children = [child.tag for child in root.find("part/measure")]
    assert children[0] == "barline"
    assert children.index("barline") < children.index("note")


def test_a_right_barline_is_written_after_the_music() -> None:
    measure = MeasureSpec(
        number=1,
        events=[EventSpec(kind="rest", duration="1/1", notated_duration="1/1")],
        barlines=[BarlineSpec(location="right", style="light-heavy")],
    )
    root = score_to_element(_one_part_score([measure]))
    children = [child.tag for child in root.find("part/measure")]
    assert children[-1] == "barline"


def test_a_chord_carries_its_marks_once() -> None:
    """A slur written on every note of a chord opens as many slurs as there
    are notes and closes one, which leaves a number open for the rest of the
    part - and a reader that tracks slurs by number then drops every later
    slur that reuses it."""
    events = measure_events("c4,e4,g4:1/2( c4,e4,g4:1/2)", "m")
    root = score_to_element(_one_part_score([MeasureSpec(number=1, events=events)]))
    notes = root.findall("part/measure/note")
    assert len(notes) == 6
    slurs = [len(note.findall("notations/slur")) for note in notes]
    assert slurs == [1, 0, 0, 1, 0, 0]


def test_a_chord_ties_every_one_of_its_notes() -> None:
    """The other half of the rule: a tie belongs to each note, not the event."""
    events = measure_events("c4,e4:1/2~ c4,e4:1/2+", "m")
    root = score_to_element(_one_part_score([MeasureSpec(number=1, events=events)]))
    notes = root.findall("part/measure/note")
    assert [len(note.findall("notations/tied")) for note in notes] == [1, 1, 1, 1]


def test_a_chord_is_beamed_once() -> None:
    events = measure_events("c4,e4:1/8 d4,f4:1/8 e4,g4:1/8 f4,a4:1/8", "m")
    measure = MeasureSpec(number=1, events=events)
    beam_measure(measure, Fraction(1, 2))
    root = score_to_element(_one_part_score([measure]))
    notes = root.findall("part/measure/note")
    assert [len(note.findall("beam")) for note in notes] == [1, 0, 1, 0, 1, 0, 1, 0]


def test_a_clef_with_an_offset_is_written_between_the_notes() -> None:
    """A part that climbs out of its clef changes where the music does."""
    events = measure_events("c4:1/4 d4:1/4 e4:1/4 f4:1/4", "m")
    measure = MeasureSpec(
        number=1,
        events=events,
        clefs=[ClefSpec(sign="C", line=4, offset="1/2")],
    )
    root = score_to_element(_one_part_score([measure]))
    children = [child.tag for child in root.find("part/measure")]
    # the opening attributes, two notes, the clef change, two more notes, and the
    # final bar line that ends every piece
    assert children == ["attributes", "note", "note", "attributes", "note", "note",
                        "barline"]
    assert root.findall("part/measure/attributes/clef/sign")[-1].text == "C"


def _closing(measures: list[MeasureSpec]) -> list[tuple[str | None, str | None]]:
    root = score_to_element(_one_part_score(measures))
    return [(line.get("location"), line.findtext("bar-style"))
            for line in root.findall("part/measure/barline")]


def test_every_piece_ends_on_a_final_bar_line() -> None:
    """The copyist's plain last bar line, or none, ends the score as players read it."""
    bars = [MeasureSpec(number=1, events=measure_events("c4:1/1", "a")),
            MeasureSpec(number=2, events=measure_events("d4:1/1", "b"),
                        barlines=[BarlineSpec(style="regular")])]
    assert _closing(bars) == [("right", "light-heavy")]
    bars[1] = bars[1].model_copy(update={"barlines": []})
    assert _closing(bars) == [("right", "light-heavy")]


def test_a_piece_ending_on_a_repeat_keeps_it() -> None:
    repeat = BarlineSpec(style="light-heavy", repeat=RepeatSpec(direction="backward"))
    bars = [MeasureSpec(number=1, events=measure_events("c4:1/1", "a"), barlines=[repeat])]
    root = score_to_element(_one_part_score(bars))
    line = root.find("part/measure/barline")
    assert line is not None and line.find("repeat").get("direction") == "backward"


def test_the_final_bar_line_is_not_kept_in_the_model() -> None:
    """Read back, the last bar has no bar line: a bar added after it finds none."""
    bars = [MeasureSpec(number=1, events=measure_events("c4:1/1", "a")),
            MeasureSpec(number=2, events=measure_events("d4:1/1", "b"))]
    back = score_from_musicxml(score_to_musicxml(_one_part_score(bars)))
    assert [m.barlines for m in back.parts[0].measures] == [[], []]


def test_a_tempo_mark_on_a_rehearsal_marks_beat_is_printed_beside_the_box() -> None:
    """Over the box it collides; a player's part prints it an eighth later."""
    from src.models import DirectionSpec, MeasureSpec, PartSpec, ScoreSpec
    from src.score.musicxml import score_to_musicxml
    from src.score.notation import measure_events

    def bar(number: int, directions: list) -> MeasureSpec:
        return MeasureSpec(number=number, events=measure_events("d5:1/2 d5:1/2", f"m{number}"),
                           directions=directions)

    score = ScoreSpec(document_id="d", title="t", parts=[PartSpec(id="P1", name="Sax", measures=[
        bar(1, [DirectionSpec(id="t0", kind="tempo", value="Andante", bpm=80, offset="0/1",
                              staff=1)]),
        bar(2, [DirectionSpec(id="r1", kind="rehearsal", value="B", offset="0/1", staff=1),
                DirectionSpec(id="t1", kind="tempo", value="Più vivo", bpm=168, offset="0/1",
                              staff=1)])])])
    root = ET.fromstring(score_to_musicxml(score))
    measures = root.findall("part/measure")
    divisions = int(root.findtext("part/measure/attributes/divisions"))
    first = [d for d in measures[0].iter("direction") if d.find(".//metronome") is not None]
    second = [d for d in measures[1].iter("direction") if d.find(".//metronome") is not None]
    assert first[0].find("offset") is None                 # no box: on the downbeat
    assert int(second[0].findtext("offset")) == divisions // 2   # an eighth after the box
