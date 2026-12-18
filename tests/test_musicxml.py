"""MusicXML generation and import fidelity."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.models import (
    BarlineSpec,
    BeamSpec,
    ClefSpec,
    DirectionSpec,
    EndingSpec,
    EventSpec,
    FiguredBassItemSpec,
    FiguredBassSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    KeySignatureSpec,
    LyricSpec,
    PartGroupSpec,
    PitchSpec,
    RepeatSpec,
    SpannerMark,
    StaffSpec,
    TimeSignatureSpec,
    TupletSpec,
    normalize_measure_identity,
)
from src.score.musicxml import score_to_musicxml, subset_score, write_musicxml
from src.score.musicxml_import import (
    fingerprint_differences,
    load_musicxml,
    score_from_musicxml,
    structural_fingerprint,
    write_mxl,
)
from tests.conftest import build_score, note, rest, tempo, unpitched


def _body(xml: str) -> ET.Element:
    return ET.fromstring(xml.split("\n", 2)[2])


def _roundtrip_differences(score) -> list[dict[str, object]]:
    xml = score_to_musicxml(score)
    reimported = score_from_musicxml(xml)
    return fingerprint_differences(
        structural_fingerprint(score), structural_fingerprint(reimported)
    )


# --------------------------------------------------------------- basic output
def test_document_declaration_and_root() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="basic")
    xml = score_to_musicxml(score)
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8" standalone="no"?>')
    assert "score-partwise" in xml
    assert 'version="4.0"' in xml
    root = _body(xml)
    assert root.tag == "score-partwise"
    assert root.findtext("identification/encoding/software") == "MuseScore Scribe MCP"


def test_empty_measure_becomes_a_full_measure_rest_per_staff() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="empty")
    root = _body(score_to_musicxml(score))
    rests = root.findall('part/measure/note/rest[@measure="yes"]')
    assert len(rests) == 2


def test_a_rest_filling_an_upbeat_prints_its_own_value() -> None:
    score = build_score(instruments=["flute"], measures=2, document_id="upbeat")
    first = score.parts[0].measures[0]
    first.actual_duration = "1/4"
    first.implicit = True
    first.events = [rest("r0", duration="1/4")]
    root = _body(score_to_musicxml(score))
    upbeat = root.find("part/measure")
    assert upbeat is not None
    assert upbeat.find('note/rest[@measure="yes"]') is None
    assert upbeat.findtext("note/type") == "quarter"
    # A whole bar of rest is still the bar's own rest.
    assert root.findall('part/measure/note/rest[@measure="yes"]')


def test_multi_staff_part_declares_staves_and_a_brace() -> None:
    score = build_score(instruments=["organ"], measures=1, document_id="ms")
    root = _body(score_to_musicxml(score))
    attributes = root.find("part/measure/attributes")
    assert attributes is not None
    assert attributes.findtext("staves") == "3"
    assert attributes.findtext("part-symbol") == "brace"
    assert len(attributes.findall("clef")) == 3


def test_transposition_is_written_for_transposing_parts() -> None:
    score = build_score(instruments=["bb-clarinet"], measures=1, document_id="tr")
    transpose = _body(score_to_musicxml(score)).find("part/measure/attributes/transpose")
    assert transpose is not None
    assert transpose.findtext("diatonic") == "-1"
    assert transpose.findtext("chromatic") == "-2"


def test_octave_clef_is_written() -> None:
    score = build_score(instruments=["classical-guitar"], measures=1, document_id="oc")
    clef = _body(score_to_musicxml(score)).find("part/measure/attributes/clef")
    assert clef is not None
    assert clef.findtext("sign") == "G"
    assert clef.findtext("clef-octave-change") == "-1"


def test_part_groups_are_written_with_brackets() -> None:
    score = build_score(instruments=["violin", "viola", "violoncello"], measures=1, document_id="pg")
    score.part_groups = [
        PartGroupSpec(
            id="g1",
            name="Strings",
            symbol="bracket",
            group_barline="yes",
            part_ids=[part.id for part in score.parts],
        )
    ]
    root = _body(score_to_musicxml(score))
    groups = root.findall("part-list/part-group")
    assert [item.get("type") for item in groups] == ["start", "stop"]
    assert groups[0].findtext("group-name") == "Strings"
    assert groups[0].findtext("group-symbol") == "bracket"


def test_staff_details_are_written_and_imported() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="sd")
    score.parts[0].staff_details = [
        StaffSpec(number=1, visible=True, lines=5),
        StaffSpec(number=2, visible=False, lines=1),
    ]
    xml = score_to_musicxml(score)
    details = _body(xml).findall("part/measure/attributes/staff-details")
    assert len(details) == 2
    assert details[1].get("print-object") == "no"
    reimported = score_from_musicxml(xml)
    imported = {item.number: item for item in reimported.parts[0].staff_details}
    assert imported[2].visible is False
    assert imported[2].lines == 1


# ----------------------------------------------------------------- notation
def test_percussion_note_carries_display_position_and_notehead() -> None:
    score = build_score(instruments=["snare-drum"], measures=1, document_id="perc")
    score.parts[0].measures[0].events = [
        unpitched("p1", "snare-drum.side-stick", duration="1/1")
    ]
    note_el = _body(score_to_musicxml(score)).find("part/measure/note")
    assert note_el is not None
    unpitched_el = note_el.find("unpitched")
    assert unpitched_el is not None
    # A part holding one percussion instrument uses a one-line staff, which is
    # MuseScore line 0 and therefore the F5 display position.
    assert unpitched_el.findtext("display-step") == "F"
    assert unpitched_el.findtext("display-octave") == "5"
    # MuseScore's "cross" notehead group is an X, which MusicXML spells "x".
    assert note_el.findtext("notehead") == "x"


def test_bass_drum_stem_direction_is_written() -> None:
    score = build_score(instruments=["bass-drum"], measures=1, document_id="bd")
    score.parts[0].measures[0].events = [unpitched("p1", "bass-drum.hit", duration="1/1")]
    note_el = _body(score_to_musicxml(score)).find("part/measure/note")
    assert note_el is not None
    # MuseScore's concert bass drum drumset states DirectionV.UP.
    assert note_el.findtext("stem") == "up"


def test_tuplet_writes_time_modification_and_brackets() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="tup")
    score.parts[0].measures[0].events = [
        EventSpec(
            id=f"t{index}",
            kind="note",
            offset=f"{index}/12",
            duration="1/12",
            notated_duration="1/8",
            tuplet=TupletSpec(actual_notes=3, normal_notes=2, bracket=True, show_number="actual"),
            tuplet_marks=[SpannerMark(type="start" if index == 0 else "stop")]
            if index in (0, 2)
            else [],
            pitches=[PitchSpec(step="C", octave=5)],
        )
        for index in range(3)
    ] + [
        EventSpec(
            id="r1", kind="rest", offset="1/4", duration="3/4",
            notated_duration="1/2", dots=1,
        )
    ]
    root = _body(score_to_musicxml(score))
    modification = root.find("part/measure/note/time-modification")
    assert modification is not None
    assert modification.findtext("actual-notes") == "3"
    tuplet = root.find("part/measure/note/notations/tuplet")
    assert tuplet is not None
    assert tuplet.get("bracket") == "yes"
    assert tuplet.get("show-number") == "actual"


def test_grace_note_writes_grace_and_no_duration() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="grace")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="g1", kind="note", offset="0/1", duration="0/1", notated_duration="1/8",
            grace="acciaccatura", pitches=[PitchSpec(step="D", octave=5)],
        ),
        note("n1", "C", 5, duration="1/1"),
    ]
    notes = _body(score_to_musicxml(score)).findall("part/measure/note")
    assert notes[0].find("grace") is not None
    assert notes[0].find("grace").get("slash") == "yes"
    assert notes[0].find("duration") is None


def test_grace_notes_at_one_offset_keep_their_order_whatever_their_ids() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="graces")
    score.parts[0].measures[0].events = [
        EventSpec(id=identifier, kind="note", offset="0/1", duration="0/1",
                  notated_duration="1/16", grace="appoggiatura",
                  pitches=[PitchSpec(step=step, octave=5)])
        for identifier, step in (("z9", "E"), ("a1", "F"), ("m5", "G"))
    ] + [note("n1", "C", 5, duration="1/1")]
    notes = _body(score_to_musicxml(score)).findall("part/measure/note")
    assert [n.findtext("pitch/step") for n in notes] == ["E", "F", "G", "C"]


def test_articulations_ornaments_and_fermata() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="art")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1", kind="note", offset="0/1", duration="1/1",
            pitches=[PitchSpec(step="C", octave=5)],
            articulations=["accent", "staccato"],
            ornaments=["trill-mark"],
            tremolo=3,
            fermata="normal",
            slurs=[SpannerMark(type="start")],
        )
    ]
    notations = _body(score_to_musicxml(score)).find("part/measure/note/notations")
    assert notations is not None
    assert notations.find("articulations/accent") is not None
    assert notations.find("articulations/staccato") is not None
    assert notations.find("ornaments/trill-mark") is not None
    assert notations.find("ornaments/tremolo").text == "3"
    assert notations.find("fermata") is not None
    assert notations.find("slur").get("type") == "start"


def test_lyrics_are_written() -> None:
    score = build_score(instruments=["soprano"], measures=1, document_id="lyr")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1", kind="note", offset="0/1", duration="1/1",
            pitches=[PitchSpec(step="C", octave=5)],
            lyrics=[LyricSpec(text="sing", syllabic="single", number=1)],
        )
    ]
    lyric = _body(score_to_musicxml(score)).find("part/measure/note/lyric")
    assert lyric is not None
    assert lyric.findtext("text") == "sing"
    assert lyric.findtext("syllabic") == "single"


def test_harmony_and_figured_bass_are_written() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="hfb")
    measure = score.parts[0].measures[0]
    measure.harmonies = [
        HarmonySpec(id="h1", root_step="C", root_alter=1, kind="dominant", kind_text="7",
                    bass_step="E", bass_alter=-1)
    ]
    measure.figured_bass = [
        FiguredBassSpec(
            id="f1",
            parentheses=True,
            figures=[
                FiguredBassItemSpec(prefix="sharp", figure_number="6"),
                FiguredBassItemSpec(figure_number="4", extend=True),
            ],
        )
    ]
    root = _body(score_to_musicxml(score))
    harmony = root.find("part/measure/harmony")
    assert harmony is not None
    assert harmony.findtext("root/root-step") == "C"
    assert harmony.findtext("root/root-alter") == "1"
    assert harmony.find("kind").get("text") == "7"
    assert harmony.findtext("bass/bass-step") == "E"
    figured = root.find("part/measure/figured-bass")
    assert figured is not None
    assert figured.get("parentheses") == "yes"
    figures = figured.findall("figure")
    assert figures[0].findtext("prefix") == "sharp"
    assert figures[0].findtext("figure-number") == "6"
    assert figures[1].find("extend") is not None


def test_repeats_endings_and_navigation_marks() -> None:
    score = build_score(instruments=["flute"], measures=2, document_id="rep")
    score.parts[0].measures[0].barlines = [
        BarlineSpec(location="left", repeat=RepeatSpec(direction="forward")),
        BarlineSpec(location="right", ending=EndingSpec(number="1", type="start")),
    ]
    score.parts[0].measures[1].barlines = [
        BarlineSpec(
            location="right",
            style="light-heavy",
            repeat=RepeatSpec(direction="backward", times=2),
            ending=EndingSpec(number="1", type="stop"),
        )
    ]
    score.parts[0].measures[0].directions = [
        DirectionSpec(id="s1", kind="segno", offset="0/1"),
        DirectionSpec(id="c1", kind="coda", offset="1/2"),
    ]
    root = _body(score_to_musicxml(score))
    repeats = root.findall("part/measure/barline/repeat")
    assert [item.get("direction") for item in repeats] == ["forward", "backward"]
    assert repeats[1].get("times") == "2"
    endings = root.findall("part/measure/barline/ending")
    assert [item.get("type") for item in endings] == ["start", "stop"]
    assert root.find("part/measure/direction/direction-type/segno") is not None
    assert root.find("part/measure/direction/sound[@segno='segno']") is not None


def test_layout_breaks_and_multi_measure_rests() -> None:
    score = build_score(instruments=["flute"], measures=3, document_id="lay")
    score.parts[0].measures[1].print_new_system = True
    score.parts[0].measures[2].print_new_page = True
    score.parts[0].measures[0].multiple_rest = 3
    root = _body(score_to_musicxml(score))
    prints = root.findall("part/measure/print")
    assert prints[0].get("new-system") == "yes"
    assert prints[1].get("new-page") == "yes"
    assert root.find("part/measure/attributes/measure-style/multiple-rest").text == "3"


def test_multiple_voices_use_backup() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="voices")
    score.parts[0].measures[0].events = [
        note("v1", "C", 5, duration="1/1", voice=1, staff=1),
        note("v2", "E", 4, duration="1/1", voice=2, staff=1),
        note("v3", "C", 3, duration="1/1", voice=1, staff=2),
    ]
    root = _body(score_to_musicxml(score))
    assert len(root.findall("part/measure/backup")) == 2
    voices = [item.text for item in root.findall("part/measure/note/voice")]
    assert voices == ["1", "2", "1"]


def test_instrument_change_writes_a_score_instrument_and_sound() -> None:
    score = build_score(instruments=["bb-clarinet"], measures=2, document_id="ic")
    score.parts[0].measures[1].instrument_changes = [
        InstrumentChangeSpec(
            id="ic1", offset="0/1", staff=1, instrument_id="a-clarinet",
            instrument_name="Clarinet in A", instrument_sound="wind.reed.clarinet.a",
        )
    ]
    root = _body(score_to_musicxml(score))
    instruments = root.findall("part-list/score-part/score-instrument")
    assert len(instruments) == 2
    # MusicXML 4.0 has no <instrument> inside <sound>: the change is <instrument-change>
    assert root.find("part/measure/direction/sound/instrument") is None
    selected = root.find("part/measure/direction/sound/instrument-change")
    assert selected is not None
    assert selected.get("id") == instruments[1].get("id")
    assert selected.findtext("instrument-sound") == "wind.reed.clarinet.a"
    back = score_from_musicxml(score_to_musicxml(score)).parts[0]
    assert [item.instrument_id for item in back.measures[1].instrument_changes] == ["a-clarinet"]
    assert back.measures[1].directions == []


def test_tempo_direction_writes_a_metronome_and_sound() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="tempo")
    score.parts[0].measures[0].directions = [tempo("t1", 72, "quarter", 1)]
    root = _body(score_to_musicxml(score))
    metronome = root.find("part/measure/direction/direction-type/metronome")
    assert metronome is not None
    assert metronome.findtext("beat-unit") == "quarter"
    assert len(metronome.findall("beat-unit-dot")) == 1
    assert metronome.findtext("per-minute") == "72"
    # <sound tempo> counts quarter notes: a dotted quarter at 72 is 108 of them
    assert root.find("part/measure/direction/sound").get("tempo") == "108"


def test_a_tempo_word_prints_before_its_metronome_mark() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="tempo")
    mark = tempo("t1", 80, "half")
    mark.value = "Moderato"
    score.parts[0].measures[0].directions = [mark]
    root = _body(score_to_musicxml(score))
    kinds = [child[0].tag for child in root.findall("part/measure/direction/direction-type")]
    assert kinds == ["words", "metronome"]
    assert root.findtext("part/measure/direction/direction-type/words") == "Moderato"
    assert root.findtext("part/measure/direction/direction-type/metronome/per-minute") == "80"


def test_unrepresentable_duration_raises_a_clear_error() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="bad")
    score.divisions = 4
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1", kind="note", offset="0/1", duration="1/64",
            notated_duration="1/64", pitches=[PitchSpec(step="C", octave=5)],
        )
    ]
    with pytest.raises(ValueError, match="divisions"):
        score_to_musicxml(score)


def test_nonstandard_notated_duration_raises() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="bad2")
    score.parts[0].measures[0].events = [
        EventSpec(
            id="n1", kind="note", offset="0/1", duration="5/16",
            notated_duration="5/16", pitches=[PitchSpec(step="C", octave=5)],
        ),
        EventSpec(
            id="r1", kind="rest", offset="5/16", duration="11/16",
            notated_duration="1/2",
        ),
    ]
    with pytest.raises(ValueError, match="note type"):
        score_to_musicxml(score)


# ------------------------------------------------------------- round trips
def test_empty_full_catalog_score_round_trips_exactly() -> None:
    from src.instruments import INSTRUMENT_CATALOG

    score = build_score(
        instruments=[item.id for item in INSTRUMENT_CATALOG], measures=2, document_id="cat"
    )
    assert _roundtrip_differences(score) == []


@pytest.mark.parametrize(
    "instruments",
    [
        ["flute", "bb-clarinet"],
        ["piano", "organ", "harp"],
        ["snare-drum", "bass-drum", "timpani"],
        ["violin", "viola", "violoncello", "contrabass"],
        ["classical-guitar", "tenor-voice"],
    ],
)
def test_instrument_groups_round_trip(instruments: list[str]) -> None:
    score = build_score(instruments=instruments, measures=2, document_id="grp")
    assert _roundtrip_differences(score) == []


def test_dotted_and_plain_durations_round_trip() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="dur")
    score.parts[0].measures[0].events = [
        note("n1", "G", 5, offset="0/1", duration="1/4"),
        EventSpec(
            id="r1", kind="rest", offset="1/4", duration="3/4",
            notated_duration="1/2", dots=1,
        ),
    ]
    assert _roundtrip_differences(score) == []


def test_notation_rich_measure_round_trips() -> None:
    score = build_score(instruments=["flute", "piano"], measures=2, document_id="rich")
    flute = score.parts[0]
    flute.measures[0].events = [
        EventSpec(
            id="n1", kind="note", offset="0/1", duration="1/4",
            pitches=[PitchSpec(step="C", alter=1, octave=5)],
            accidental="sharp",
            articulations=["accent", "tenuto"],
            ornaments=["trill-mark"],
            slurs=[SpannerMark(type="start")],
            ties=["start"],
            beams=[BeamSpec(number=1, value="begin")],
            lyrics=[LyricSpec(text="ah", syllabic="single")],
        ),
        EventSpec(
            id="n2", kind="note", offset="1/4", duration="1/4",
            pitches=[PitchSpec(step="C", alter=1, octave=5)],
            ties=["stop"],
            slurs=[SpannerMark(type="stop")],
            beams=[BeamSpec(number=1, value="end")],
            fermata="normal",
        ),
        rest("r1", offset="1/2", duration="1/2"),
    ]
    flute.measures[0].directions = [
        DirectionSpec(id="d1", kind="dynamic", value="pp", offset="0/1"),
        DirectionSpec(id="d2", kind="words", value="dolce", offset="1/4", font_style="italic"),
        DirectionSpec(id="d3", kind="rehearsal", value="A", offset="0/1"),
        tempo("d4", 96, "quarter", 0),
    ]
    flute.measures[1].key = KeySignatureSpec(fifths=3, mode="major")
    flute.measures[1].time = TimeSignatureSpec(beats="3", beat_type=4)
    flute.measures[1].clefs = [ClefSpec(sign="G", line=2, octave_change=1, staff=1)]
    flute.measures[1].events = [
        EventSpec(id="r2", kind="rest", offset="0/1", duration="3/4")
    ]
    piano = score.parts[1]
    piano.measures[1].time = TimeSignatureSpec(beats="3", beat_type=4)
    piano.measures[1].events = [
        EventSpec(id="pr1", kind="rest", offset="0/1", duration="3/4", staff=1),
        EventSpec(id="pr2", kind="rest", offset="0/1", duration="3/4", staff=2),
    ]
    assert _roundtrip_differences(score) == []


def test_percussion_round_trips_with_its_display_position() -> None:
    score = build_score(instruments=["snare-drum", "bass-drum"], measures=1, document_id="pr")
    score.parts[0].measures[0].events = [
        unpitched("s1", "snare-drum.hit", offset="0/1", duration="1/2"),
        unpitched("s2", "snare-drum.rim", offset="1/2", duration="1/2"),
    ]
    score.parts[1].measures[0].events = [
        unpitched("b1", "bass-drum.hit", offset="0/1", duration="1/1")
    ]
    xml = score_to_musicxml(score)
    reimported = score_from_musicxml(xml)
    events = reimported.parts[0].measures[0].events
    assert [item.kind for item in events] == ["unpitched", "unpitched"]
    assert events[0].unpitched is not None
    # Line 0 on the one-line staff MuseScore gives a part that holds a single
    # percussion instrument, which is the F5 display position.
    assert (events[0].unpitched.display_step, events[0].unpitched.display_octave) == ("F", 5)
    # "snare-drum.rim" is an alias of the side stick, whose MuseScore "cross"
    # notehead is MusicXML's "x".
    assert events[1].unpitched.sound_id == "snare-drum.side-stick"
    assert events[1].unpitched.notehead == "x"
    assert reimported.parts[0].percussion is True


def test_mxl_round_trip_matches_plain_musicxml(tmp_path: Path) -> None:
    score = build_score(instruments=["flute", "timpani"], measures=2, document_id="mxl")
    score.parts[0].measures[0].events = [note("n1", "A", 5, duration="1/1")]
    xml = score_to_musicxml(score)
    target = tmp_path / "out.mxl"
    write_mxl(xml, target)
    from_archive = load_musicxml(target)
    assert fingerprint_differences(
        structural_fingerprint(score), structural_fingerprint(from_archive)
    ) == []


def test_write_musicxml_creates_parents_and_leaves_no_temporary(tmp_path: Path) -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="w")
    target = tmp_path / "nested" / "deeper" / "score.musicxml"
    write_musicxml(score, target)
    assert target.exists()
    assert not list(target.parent.glob("*.tmp"))


def test_import_rejects_score_timewise() -> None:
    with pytest.raises(ValueError, match="score-partwise"):
        score_from_musicxml("<?xml version='1.0'?><score-timewise/>")


def test_import_requires_at_least_one_part() -> None:
    with pytest.raises(ValueError, match="no parts"):
        score_from_musicxml(
            "<?xml version='1.0'?><score-partwise><part-list/></score-partwise>"
        )


def test_import_resolves_catalog_metadata_from_the_sound_id() -> None:
    score = build_score(instruments=["bb-clarinet"], measures=1, document_id="meta")
    reimported = score_from_musicxml(score_to_musicxml(score))
    part = reimported.parts[0]
    assert part.musescore_instrument_id == "bb-clarinet"
    assert part.preferred_accidentals == "sharps"
    assert part.sounding_pitch_range is not None
    assert part.transpose is not None and part.transpose.total_chromatic() == -2


def test_import_aligns_a_part_that_omits_a_measure() -> None:
    xml = """<?xml version="1.0"?>
    <score-partwise version="4.0">
      <part-list>
        <score-part id="P1"><part-name>A</part-name></score-part>
        <score-part id="P2"><part-name>B</part-name></score-part>
      </part-list>
      <part id="P1">
        <measure number="1"><attributes><divisions>480</divisions></attributes>
          <note><rest measure="yes"/><duration>1920</duration><voice>1</voice><type>whole</type></note></measure>
        <measure number="2">
          <note><rest measure="yes"/><duration>1920</duration><voice>1</voice><type>whole</type></note></measure>
      </part>
      <part id="P2">
        <measure number="1"><attributes><divisions>480</divisions></attributes>
          <note><rest measure="yes"/><duration>1920</duration><voice>1</voice><type>whole</type></note></measure>
      </part>
    </score-partwise>
    """
    score = score_from_musicxml(xml)
    assert [len(part.measures) for part in score.parts] == [2, 2]
    assert score.measure_labels() == ["1", "2"]


# --------------------------------------------------------------------- subsets
def test_subset_carries_the_effective_attributes_forward() -> None:
    score = build_score(instruments=["flute"], measures=4, document_id="sub")
    part = score.parts[0]
    part.measures[1].key = KeySignatureSpec(fifths=2, mode="major")
    part.measures[1].time = TimeSignatureSpec(beats="3", beat_type=4)
    part.measures[1].clefs = [ClefSpec(sign="F", line=4, staff=1)]
    part.measures[1].events = [EventSpec(id="r1", kind="rest", offset="0/1", duration="3/4")]
    part.measures[2].events = [EventSpec(id="r2", kind="rest", offset="0/1", duration="3/4")]
    part.measures[3].events = [EventSpec(id="r3", kind="rest", offset="0/1", duration="3/4")]
    subset = subset_score(score, 3, 4)
    first = subset.parts[0].measures[0]
    assert first.key is not None and first.key.fifths == 2
    assert first.time is not None and first.time.beats == "3"
    assert [(item.sign, item.line) for item in first.clefs] == [("F", 4)]
    assert [m.number for m in subset.parts[0].measures] == [3, 4]
    assert "measures 3-4" in subset.title


def test_subset_rejects_an_empty_range() -> None:
    score = build_score(instruments=["flute"], measures=2, document_id="sub2")
    with pytest.raises(ValueError, match="Invalid measure range"):
        subset_score(score, 2, 1)
    with pytest.raises(ValueError, match="does not contain any measures"):
        subset_score(score, 9, 10)


# ------------------------------------------------------ fingerprint machinery
def test_fingerprint_difference_paths_are_specific() -> None:
    score = build_score(instruments=["flute"], measures=1, document_id="fp")
    score.parts[0].measures[0].events = [note("n1", "C", 5, duration="1/1")]
    other = build_score(instruments=["flute"], measures=1, document_id="fp")
    other.parts[0].measures[0].events = [note("n1", "D", 5, duration="1/1")]
    differences = fingerprint_differences(
        structural_fingerprint(score), structural_fingerprint(other)
    )
    assert differences
    assert any("pitches" in item["path"] for item in differences)


def test_fingerprint_difference_limit_is_respected() -> None:
    score = build_score(instruments=["flute"], measures=20, document_id="fp2")
    other = build_score(instruments=["oboe"], measures=20, document_id="fp2")
    differences = fingerprint_differences(
        structural_fingerprint(score), structural_fingerprint(other), limit=3
    )
    assert len(differences) <= 3


def test_fingerprint_reports_a_length_difference() -> None:
    short = build_score(instruments=["flute"], measures=1, document_id="len")
    long = build_score(instruments=["flute"], measures=2, document_id="len")
    differences = fingerprint_differences(
        structural_fingerprint(short), structural_fingerprint(long)
    )
    assert any(item["path"].endswith("[len]") for item in differences)


def test_fingers_are_written_on_their_notes_and_read_back(tmp_path) -> None:
    from src.score.musicxml import score_to_musicxml
    from src.score.musicxml_import import load_musicxml
    from src.score.notation import measure_events, score_notation
    from tests.conftest import build_score

    score = build_score(instruments=["violin"], measures=1)
    score.parts[0].measures[0].events = measure_events(
        "e5^1:1/4! a3^0,e4^(2):1/4 d4^0^(4):1/2", "f")
    text = score_to_musicxml(score)
    assert text.count("<fingering>") == 5
    path = tmp_path / "fingers.musicxml"
    path.write_text(text, encoding="utf-8")
    row = score_notation(load_musicxml(path))[0]["measures"][0]["voices"]["1"]
    assert row == "e5^1:1/4! a3^0,e4^(2):1/4 d4^0^(4):1/2"


# ------------------------------------------- what the writer puts where
def _notes_of(xml: str) -> list[ET.Element]:
    return _body(xml).findall("part/measure/note")


def test_a_chord_prints_its_accidental_on_the_note_it_belongs_to() -> None:
    from src.score.notation import measure_content

    events, _ = measure_content("d4,f#4:1/4% r:1/4 r:1/2", "m1")
    score = build_score(instruments=["flute"], measures=1, document_id="acc")
    score.parts[0].measures[0].events = events
    first, second = _notes_of(score_to_musicxml(score))[:2]
    assert first.findtext("accidental") == "natural"
    assert second.find("accidental") is None
    back = score_from_musicxml(score_to_musicxml(score)).parts[0].measures[0].events[0]
    assert back.accidental == "natural"


def test_the_first_bar_gives_every_staff_its_clef() -> None:
    score = build_score(instruments=["piano"], measures=1, document_id="clefs")
    score.parts[0].measures[0].clefs = [ClefSpec(sign="C", line=3, staff=1)]
    clefs = _body(score_to_musicxml(score)).findall("part/measure/attributes/clef")
    assert [(clef.get("number"), clef.findtext("sign")) for clef in clefs] == [
        ("1", "C"), ("2", "F")]


def test_an_instrument_change_inside_a_bar_leaves_the_notes_before_it_alone() -> None:
    score = build_score(instruments=["bb-clarinet"], measures=2, document_id="change")
    part = score.parts[0]
    part.measures[0].events = [note("before", "C", 5, duration="1/2"),
                               note("after", "D", 5, offset="1/2", duration="1/2")]
    part.measures[0].instrument_changes = [InstrumentChangeSpec(
        id="ic", offset="1/2", instrument_id="a-clarinet", instrument_name="Clarinet in A")]
    from src.score.normalize import normalize_score

    normalize_score(score)
    root = _body(score_to_musicxml(score))
    notes = root.findall("part/measure/note")
    instruments = [n.find("instrument").get("id") for n in notes[:2]]  # type: ignore[union-attr]
    assert instruments[0].endswith("-I1") and instruments[1].endswith("-IC-ic")
    bar = root.find("part/measure")
    assert bar is not None
    children = list(bar)
    opening = children[[child.tag for child in children].index("attributes")]
    # the bar opens in B-flat; A's transposition comes in front of the second note
    assert opening.findtext("transpose/chromatic") == "-2"
    later = [i for i, child in enumerate(children)
             if child.tag == "attributes" and child.find("transpose") is not None]
    assert len(later) == 2
    assert children[later[1]].findtext("transpose/chromatic") == "-3"
    assert later[1] < children.index(notes[1])


def test_a_range_opens_in_the_clef_and_transposition_it_is_in() -> None:
    score = build_score(instruments=["violoncello"], measures=2, document_id="range")
    first, second = score.parts[0].measures
    first.clefs = [ClefSpec(sign="C", line=4, offset="1/2")]
    first.events = [note("a", "C", 3, duration="1/2"), note("b", "C", 4, offset="1/2",
                                                            duration="1/2")]
    second.events = [note("c", "D", 4, duration="1/1")]
    subset = subset_score(score, 2, 2)
    assert [(c.sign, c.line, c.offset) for c in subset.parts[0].measures[0].clefs] == [
        ("C", 4, None)]
    clefs = _body(score_to_musicxml(subset)).findall("part/measure/attributes/clef")
    assert [clef.findtext("sign") for clef in clefs] == ["C"]

    clarinet = build_score(instruments=["bb-clarinet"], measures=3, document_id="muta")
    clarinet.parts[0].measures[0].instrument_changes = [InstrumentChangeSpec(
        id="ic", offset="1/2", instrument_id="a-clarinet")]
    from src.score.normalize import normalize_score

    normalize_score(clarinet)
    later = subset_score(clarinet, 2, 3)
    assert later.parts[0].transpose is not None
    assert later.parts[0].transpose.chromatic == -3


def test_a_clef_inside_a_held_note_or_after_the_last_one_is_still_written() -> None:
    score = build_score(instruments=["violoncello"], measures=1, document_id="held")
    measure = score.parts[0].measures[0]
    measure.clefs = [ClefSpec(sign="C", line=4, offset="1/2")]
    measure.events = [note("a", "C", 4, duration="1/1")]
    xml = score_to_musicxml(score)
    bar = _body(xml).find("part/measure")
    assert bar is not None
    tags = [child.tag for child in bar]
    clef_at = [i for i, child in enumerate(bar)
               if child.tag == "attributes" and child.find("clef/sign") is not None
               and child.findtext("clef/sign") == "C"]
    assert clef_at, tags
    back = score_from_musicxml(xml).parts[0].measures[0].clefs
    assert [(c.sign, c.offset) for c in back] == [("F", None), ("C", "1/2")]


def test_elements_are_written_in_musicxml_order() -> None:
    score = build_score(instruments=["snare-drum", "flute"], measures=1, document_id="order")
    score.source = "A source"
    drum, flute = score.parts
    grace = EventSpec(id="g", kind="note", duration="0/1", notated_duration="1/8",
                      grace="acciaccatura", cue=True,
                      pitches=[PitchSpec(step="D", octave=5), PitchSpec(step="F", octave=5)])
    played = note("n", "E", 5, duration="1/1")
    played.instrument_id = "P2-I1"
    played.ties = ["start"]
    flute.measures[0].events = [grace, played]
    flute.measures[0].barlines = [BarlineSpec(location="right", style="light-light",
                                              fermata="normal",
                                              ending=EndingSpec(number="1", type="stop"))]
    drum.measures[0].events = [unpitched("s1", "snare-drum.hit"),
                               unpitched("s2", "snare-drum.rim", offset="1/4"),
                               rest("r", offset="1/2", duration="1/2")]
    drum.staff_details = [StaffSpec(number=1, lines=1, staff_type="percussion")]
    from src.score.normalize import normalize_score

    normalize_score(score)
    root = _body(score_to_musicxml(score))
    identification = [child.tag for child in root.find("identification")]  # type: ignore[union-attr]
    assert identification.index("encoding") < identification.index("source")
    for score_part in root.findall("part-list/score-part"):
        tags = [child.tag for child in score_part]
        if "midi-instrument" in tags:
            assert max(i for i, t in enumerate(tags) if t == "score-instrument") < \
                tags.index("midi-instrument")
    order = ["grace", "cue", "chord", "pitch", "unpitched", "rest", "duration", "tie",
             "instrument", "voice", "type"]
    for element in root.iter("note"):
        seen = [child.tag for child in element if child.tag in order]
        assert seen == sorted(seen, key=order.index), seen
    member = [n for n in root.iter("note") if n.find("chord") is not None][0]
    assert [c.tag for c in member][:3] == ["grace", "cue", "chord"]
    barline = [child.tag for child in root.findall("part")[1].find("measure/barline")]  # type: ignore[union-attr]
    assert barline.index("fermata") < barline.index("ending")
    details = [child.tag for child in root.find("part/measure/attributes/staff-details")]  # type: ignore[union-attr]
    assert details.index("staff-type") < details.index("staff-lines")
