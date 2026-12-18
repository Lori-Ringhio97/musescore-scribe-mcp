"""Importer coverage for real-world MusicXML written by other programs.

Documents produced elsewhere use element orders, attribute spellings, and
partial data that our own exporter never emits. These tests feed hand-written
MusicXML through the importer directly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.score.musicxml import score_to_musicxml
from src.score.musicxml_import import (
    load_musicxml,
    read_musicxml_or_mxl,
    score_from_musicxml,
    write_mxl,
)


def wrap(part_body: str, *, part_list: str | None = None, header: str = "") -> str:
    default_part_list = """
      <score-part id="P1">
        <part-name>Test</part-name>
        <score-instrument id="P1-I1">
          <instrument-name>Test</instrument-name>
        </score-instrument>
        <midi-instrument id="P1-I1">
          <midi-channel>3</midi-channel>
          <midi-program>42</midi-program>
        </midi-instrument>
      </score-part>
    """
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  {header}
  <part-list>{part_list or default_part_list}</part-list>
  <part id="P1">{part_body}</part>
</score-partwise>
"""


def measure(inner: str, number: str = "1", attributes: str = "") -> str:
    base = attributes or "<divisions>480</divisions>"
    return f"""
    <measure number="{number}">
      <attributes>{base}</attributes>
      {inner}
    </measure>
    """


def whole_note(step: str = "C", octave: int = 5) -> str:
    return (
        f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        "<duration>1920</duration><voice>1</voice><type>whole</type></note>"
    )


# ------------------------------------------------------------------- header
def test_work_movement_and_creators_are_imported() -> None:
    header = """
    <work><work-number>Op. 1</work-number><work-title>Sonata</work-title></work>
    <movement-number>2</movement-number>
    <movement-title>Adagio</movement-title>
    <identification>
      <creator type="composer">A Composer</creator>
      <creator type="lyricist">A Lyricist</creator>
      <creator type="arranger">An Arranger</creator>
    </identification>
    """
    score = score_from_musicxml(wrap(measure(whole_note()), header=header))
    assert score.title == "Sonata"
    assert score.movement_number == "2"
    assert score.movement_title == "Adagio"
    assert score.composer == "A Composer"
    assert score.lyricist == "A Lyricist"
    assert score.arranger == "An Arranger"


def test_movement_title_is_used_when_no_work_title_exists() -> None:
    header = "<movement-title>Just a movement</movement-title>"
    score = score_from_musicxml(wrap(measure(whole_note()), header=header))
    assert score.title == "Just a movement"


def test_midi_instrument_data_is_imported() -> None:
    score = score_from_musicxml(wrap(measure(whole_note())))
    part = score.parts[0]
    assert part.midi_channel == 3
    assert part.midi_program == 42


def test_part_groups_are_imported_and_filtered() -> None:
    part_list = """
      <part-group type="start" number="1">
        <group-name>Winds</group-name>
        <group-abbreviation>Ww.</group-abbreviation>
        <group-symbol>bracket</group-symbol>
        <group-barline>yes</group-barline>
      </part-group>
      <score-part id="P1"><part-name>A</part-name></score-part>
      <part-group type="stop" number="1"/>
      <part-group type="start" number="2">
        <group-symbol>weird</group-symbol>
      </part-group>
      <part-group type="stop" number="2"/>
    """
    score = score_from_musicxml(wrap(measure(whole_note()), part_list=part_list))
    assert len(score.part_groups) == 1
    group = score.part_groups[0]
    assert group.name == "Winds"
    assert group.abbreviation == "Ww."
    assert group.symbol == "bracket"
    assert group.group_barline == "yes"


def test_unknown_group_symbol_falls_back_to_bracket() -> None:
    part_list = """
      <part-group type="start" number="1"><group-symbol>weird</group-symbol></part-group>
      <score-part id="P1"><part-name>A</part-name></score-part>
      <part-group type="stop" number="1"/>
    """
    score = score_from_musicxml(wrap(measure(whole_note()), part_list=part_list))
    assert score.part_groups[0].symbol == "bracket"


def test_missing_part_id_is_synthesized() -> None:
    xml = """<?xml version="1.0"?>
    <score-partwise version="4.0">
      <part-list><score-part><part-name>Nameless</part-name></score-part></part-list>
      <part>
        <measure number="1"><attributes><divisions>480</divisions></attributes>
          <note><rest measure="yes"/><duration>1920</duration><voice>1</voice>
          <type>whole</type></note></measure>
      </part>
    </score-partwise>
    """
    score = score_from_musicxml(xml)
    assert score.parts[0].id == "P1"


# ---------------------------------------------------------------- attributes
def test_transposition_with_an_octave_change_is_imported() -> None:
    attributes = """
      <divisions>480</divisions>
      <key><fifths>-2</fifths><mode>minor</mode><cancel>3</cancel></key>
      <time symbol="cut"><beats>2</beats><beat-type>2</beat-type></time>
      <clef number="1"><sign>F</sign><line>4</line><clef-octave-change>-1</clef-octave-change></clef>
      <transpose><diatonic>-1</diatonic><chromatic>-2</chromatic><octave-change>-1</octave-change></transpose>
    """
    score = score_from_musicxml(wrap(measure(whole_note("C", 3), attributes=attributes)))
    part = score.parts[0]
    assert part.transpose is not None
    assert part.transpose.octave_change == -1
    assert part.transpose.total_chromatic() == -14
    grid = score.measure_grid()[0]
    assert grid.key is not None and grid.key.fifths == -2
    assert grid.key.mode == "minor"
    assert grid.key.cancel == 3
    assert grid.time is not None and grid.time.symbol == "cut"
    assert grid.clefs[0].octave_change == -1


def test_percussion_clef_has_no_line() -> None:
    attributes = "<divisions>480</divisions><clef><sign>percussion</sign></clef>"
    score = score_from_musicxml(
        wrap(
            measure(
                "<note><unpitched><display-step>C</display-step>"
                "<display-octave>5</display-octave></unpitched>"
                "<duration>1920</duration><voice>1</voice><type>whole</type></note>",
                attributes=attributes,
            )
        )
    )
    assert score.parts[0].measures[0].clefs[0].sign == "percussion"
    assert score.parts[0].measures[0].clefs[0].line is None
    assert score.parts[0].percussion is True


def test_multiple_staves_and_measure_style_are_imported() -> None:
    attributes = """
      <divisions>480</divisions>
      <staves>2</staves>
      <measure-style><multiple-rest>4</multiple-rest></measure-style>
    """
    body = (
        "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
        "<staff>1</staff></note>"
        "<backup><duration>1920</duration></backup>"
        "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
        "<staff>2</staff></note>"
    )
    score = score_from_musicxml(wrap(measure(body, attributes=attributes)))
    assert score.parts[0].staves == 2
    assert score.parts[0].measures[0].multiple_rest == 4


def test_measure_repeat_is_imported() -> None:
    attributes = (
        "<divisions>480</divisions>"
        '<measure-style><measure-repeat type="start">1</measure-repeat></measure-style>'
    )
    score = score_from_musicxml(wrap(measure(whole_note(), attributes=attributes)))
    assert score.parts[0].measures[0].measure_repeat == "start"


def test_print_attributes_are_imported() -> None:
    body = '<print new-system="yes" new-page="yes"/>' + whole_note()
    xml = wrap(
        f"""
        <measure number="1">
          {body}
          <attributes><divisions>480</divisions></attributes>
        </measure>
        """
    )
    score = score_from_musicxml(xml)
    assert score.parts[0].measures[0].print_new_system is True
    assert score.parts[0].measures[0].print_new_page is True


# ----------------------------------------------------------------- directions
@pytest.mark.parametrize(
    "direction_type, kind, value",
    [
        ('<words font-style="italic">dolce</words>', "words", "dolce"),
        ("<rehearsal>A</rehearsal>", "rehearsal", "A"),
        ("<dynamics><ff/></dynamics>", "dynamic", "ff"),
        ('<wedge type="crescendo" number="1" spread="15"/>', "wedge", "crescendo"),
        ('<octave-shift type="down" number="1" size="15"/>', "octave_shift", "down"),
        ('<pedal type="start" number="1"/>', "pedal", "start"),
        ('<dashes type="start" number="1"/>', "dashes", "start"),
        ('<bracket type="start" number="1" line-type="dashed"/>', "bracket", "start"),
        ("<segno/>", "segno", None),
        ("<coda/>", "coda", None),
    ],
)
def test_direction_kinds_are_imported(direction_type: str, kind: str, value: str | None) -> None:
    body = (
        f'<direction placement="above"><direction-type>{direction_type}</direction-type>'
        "<staff>1</staff></direction>" + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body)))
    directions = score.parts[0].measures[0].directions
    match = [item for item in directions if item.kind == kind]
    assert match, [item.kind for item in directions]
    assert match[0].placement == "above"
    if value is not None:
        assert match[0].value == value


def test_wedge_spread_and_octave_shift_size_are_kept() -> None:
    body = (
        '<direction><direction-type><wedge type="crescendo" number="2" spread="20"/>'
        "</direction-type></direction>"
        '<direction><direction-type><octave-shift type="up" number="3" size="15"/>'
        "</direction-type></direction>" + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body)))
    by_kind = {item.kind: item for item in score.parts[0].measures[0].directions}
    assert by_kind["wedge"].number == 2
    assert by_kind["wedge"].spread == 20
    assert by_kind["octave_shift"].number == 3
    assert by_kind["octave_shift"].size == 15


def test_unknown_direction_values_are_dropped_rather_than_invented() -> None:
    body = (
        '<direction><direction-type><wedge type="nonsense"/></direction-type></direction>'
        + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body)))
    assert [item.kind for item in score.parts[0].measures[0].directions] == []


def test_direction_offset_and_voice_are_imported() -> None:
    body = (
        whole_note()
        + '<direction><direction-type><words>later</words></direction-type>'
        "<offset>-960</offset><voice>1</voice><staff>1</staff></direction>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    direction = score.parts[0].measures[0].directions[0]
    assert direction.offset == "1/2"
    assert direction.voice == 1


def test_sound_tempo_without_a_metronome_becomes_a_tempo_direction() -> None:
    body = '<direction><sound tempo="132"/></direction>' + whole_note()
    score = score_from_musicxml(wrap(measure(body)))
    tempo = [item for item in score.parts[0].measures[0].directions if item.kind == "tempo"]
    assert tempo and tempo[0].bpm == 132


def test_metronome_wins_over_a_duplicate_sound_tempo() -> None:
    body = (
        "<direction><direction-type><metronome><beat-unit>half</beat-unit>"
        "<per-minute>60</per-minute></metronome></direction-type>"
        '<sound tempo="120"/></direction>' + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body)))
    tempos = [item for item in score.parts[0].measures[0].directions if item.kind == "tempo"]
    assert len(tempos) == 1
    assert tempos[0].beat_unit == "half"
    assert tempos[0].bpm == 60


def test_malformed_sound_tempo_is_ignored() -> None:
    body = '<direction><sound tempo="fast"/></direction>' + whole_note()
    score = score_from_musicxml(wrap(measure(body)))
    assert [item.kind for item in score.parts[0].measures[0].directions] == []


# --------------------------------------------------------------------- notes
def test_chords_are_merged_into_one_event() -> None:
    body = (
        "<note><pitch><step>C</step><octave>4</octave></pitch><duration>1920</duration>"
        "<voice>1</voice><type>whole</type></note>"
        "<note><chord/><pitch><step>E</step><octave>4</octave></pitch>"
        "<duration>1920</duration><voice>1</voice><type>whole</type></note>"
        "<note><chord/><pitch><step>G</step><octave>4</octave></pitch>"
        "<duration>1920</duration><voice>1</voice><type>whole</type></note>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    events = score.parts[0].measures[0].events
    assert len(events) == 1
    assert [pitch.step for pitch in events[0].pitches] == ["C", "E", "G"]


def test_grace_notes_are_imported_with_their_type() -> None:
    body = (
        '<note><grace slash="yes"/><pitch><step>D</step><octave>5</octave></pitch>'
        "<voice>1</voice><type>eighth</type></note>"
        "<note><grace/><pitch><step>E</step><octave>5</octave></pitch>"
        "<voice>1</voice><type>16th</type></note>" + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body)))
    events = score.parts[0].measures[0].events
    graces = [item for item in events if item.grace]
    assert [item.grace for item in graces] == ["acciaccatura", "unmeasured"]
    assert graces[0].duration == "0/1"
    assert graces[0].notated_duration == "1/8"


def test_grace_note_without_a_type_gets_a_default() -> None:
    body = (
        "<note><grace/><pitch><step>D</step><octave>5</octave></pitch><voice>1</voice></note>"
        + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body)))
    grace = [item for item in score.parts[0].measures[0].events if item.grace][0]
    assert grace.notated_duration == "1/8"


def test_accidentals_ties_beams_and_notations_are_imported() -> None:
    body = """
    <note>
      <pitch><step>F</step><alter>1</alter><octave>5</octave></pitch>
      <duration>960</duration><tie type="start"/><voice>1</voice><type>half</type>
      <accidental cautionary="yes" parentheses="yes">sharp</accidental>
      <stem>up</stem><notehead>diamond</notehead>
      <beam number="1">begin</beam>
      <notations>
        <tied type="start"/>
        <slur type="start" number="1"/>
        <articulations><accent/><staccato/></articulations>
        <ornaments><trill-mark/><tremolo type="single">3</tremolo>
          <wavy-line type="start" number="1"/></ornaments>
        <fermata type="upright">angled</fermata>
        <arpeggiate/>
        <glissando type="start" number="1" line-type="wavy"/>
      </notations>
      <lyric number="1"><syllabic>begin</syllabic><text>la</text>
        <extend type="start"/></lyric>
    </note>
    <note><pitch><step>F</step><alter>1</alter><octave>5</octave></pitch>
      <duration>960</duration><tie type="stop"/><voice>1</voice><type>half</type>
      <notations><tied type="stop"/><slur type="stop" number="1"/></notations></note>
    """
    score = score_from_musicxml(wrap(measure(body)))
    first = score.parts[0].measures[0].events[0]
    assert first.accidental == "sharp"
    assert first.accidental_cautionary is True
    assert first.accidental_parentheses is True
    assert first.stem == "up"
    assert first.notehead == "diamond"
    assert first.beams[0].value == "begin"
    assert first.ties == ["start"]
    assert first.slurs[0].type == "start"
    assert set(first.articulations) == {"accent", "staccato"}
    assert "trill-mark" in first.ornaments
    assert first.tremolo == 3
    assert first.wavy_lines[0].type == "start"
    assert first.fermata == "angled"
    assert first.arpeggiate is True
    assert first.glissandi[0].line_type == "wavy"
    assert first.lyrics[0].text == "la"
    assert first.lyrics[0].syllabic == "begin"
    assert first.lyrics[0].extend == "start"


def test_malformed_tremolo_text_is_ignored() -> None:
    body = (
        "<note><pitch><step>C</step><octave>5</octave></pitch><duration>1920</duration>"
        "<voice>1</voice><type>whole</type><notations><ornaments>"
        "<tremolo>lots</tremolo></ornaments></notations></note>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    assert score.parts[0].measures[0].events[0].tremolo is None


def test_tuplets_and_time_modification_are_imported() -> None:
    body = ""
    for index in range(3):
        marks = ""
        if index == 0:
            marks = '<notations><tuplet type="start" number="1"/></notations>'
        elif index == 2:
            marks = '<notations><tuplet type="stop" number="1"/></notations>'
        body += (
            "<note><pitch><step>C</step><octave>5</octave></pitch><duration>640</duration>"
            "<voice>1</voice><type>quarter</type><time-modification>"
            "<actual-notes>3</actual-notes><normal-notes>2</normal-notes>"
            "<normal-type>quarter</normal-type></time-modification>"
            f"{marks}</note>"
        )
    body += "<note><rest/><duration>0</duration><voice>1</voice><type>quarter</type></note>"
    score = score_from_musicxml(wrap(measure(body)))
    events = [item for item in score.parts[0].measures[0].events if item.tuplet]
    assert len(events) == 3
    assert events[0].tuplet is not None
    assert events[0].tuplet.actual_notes == 3
    assert events[0].tuplet.normal_type == "quarter"
    assert events[0].tuplet_marks[0].type == "start"


def test_incomplete_time_modification_is_ignored() -> None:
    body = (
        "<note><pitch><step>C</step><octave>5</octave></pitch><duration>1920</duration>"
        "<voice>1</voice><type>whole</type><time-modification>"
        "<actual-notes>1</actual-notes><normal-notes>0</normal-notes>"
        "</time-modification></note>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    assert score.parts[0].measures[0].events[0].tuplet is None


def test_cue_notes_and_print_object_are_imported() -> None:
    body = (
        '<note print-object="no"><cue/><pitch><step>C</step><octave>5</octave></pitch>'
        "<duration>1920</duration><voice>1</voice><type>whole</type></note>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    event = score.parts[0].measures[0].events[0]
    assert event.cue is True
    assert event.print_object is False


def test_forward_and_backup_move_the_cursor() -> None:
    body = (
        "<forward><duration>960</duration><voice>1</voice><staff>1</staff></forward>"
        "<note><pitch><step>C</step><octave>5</octave></pitch><duration>960</duration>"
        "<voice>1</voice><type>half</type></note>"
        "<backup><duration>1920</duration></backup>"
        "<note><pitch><step>E</step><octave>4</octave></pitch><duration>1920</duration>"
        "<voice>2</voice><type>whole</type></note>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    events = {item.voice: item for item in score.parts[0].measures[0].events}
    assert events[1].offset == "1/2"
    assert events[2].offset == "0/1"


def test_note_without_a_pitch_or_rest_gets_a_default_pitch() -> None:
    body = "<note><duration>1920</duration><voice>1</voice><type>whole</type></note>"
    score = score_from_musicxml(wrap(measure(body)))
    event = score.parts[0].measures[0].events[0]
    assert event.kind == "note"
    assert (event.pitches[0].step, event.pitches[0].octave) == ("C", 4)


def test_lyrics_without_text_are_skipped_and_bad_numbers_default() -> None:
    body = (
        "<note><pitch><step>C</step><octave>5</octave></pitch><duration>1920</duration>"
        "<voice>1</voice><type>whole</type>"
        "<lyric number='oops'><text>ok</text></lyric>"
        "<lyric number='2'><syllabic>single</syllabic></lyric></note>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    lyrics = score.parts[0].measures[0].events[0].lyrics
    assert len(lyrics) == 1
    assert lyrics[0].number == 1


def test_a_single_high_voice_number_maps_to_the_first_local_voice() -> None:
    body = (
        "<note><pitch><step>C</step><octave>5</octave></pitch><duration>1920</duration>"
        "<voice>9</voice><staff>1</staff><type>whole</type></note>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    assert score.parts[0].measures[0].events[0].voice == 1


def test_part_scoped_voice_numbers_map_to_staff_local_voices() -> None:
    """MusicXML numbers voices across a part; the model numbers them per staff.

    A two-staff part commonly uses voices 1-2 above and 5-6 below. Clamping
    would collapse 5 and 6 onto voice 4 and merge two independent lines.
    """
    attributes = "<divisions>480</divisions><staves>2</staves>"
    body = ""
    for staff, voices in ((1, (1, 2)), (2, (5, 6))):
        for index, voice in enumerate(voices):
            if index or staff > 1:
                body += "<backup><duration>1920</duration></backup>"
            body += (
                "<note><pitch><step>C</step>"
                f"<octave>{6 - staff - index}</octave></pitch>"
                "<duration>1920</duration>"
                f"<voice>{voice}</voice><staff>{staff}</staff>"
                "<type>whole</type></note>"
            )
    score = score_from_musicxml(wrap(measure(body, attributes=attributes)))
    events = score.parts[0].measures[0].events
    assert sorted((item.staff, item.voice) for item in events) == [
        (1, 1),
        (1, 2),
        (2, 1),
        (2, 2),
    ]


# ------------------------------------------------------------------ barlines
def test_barlines_repeats_and_endings_are_imported() -> None:
    body = (
        whole_note()
        + '<barline location="left"><bar-style>heavy-light</bar-style>'
        '<repeat direction="forward" winged="straight"/></barline>'
        '<barline location="right"><bar-style>light-heavy</bar-style>'
        '<ending number="1,2" type="stop">1.</ending>'
        '<repeat direction="backward" times="3"/>'
        "<fermata>normal</fermata></barline>"
    )
    score = score_from_musicxml(wrap(measure(body)))
    barlines = score.parts[0].measures[0].barlines
    assert len(barlines) == 2
    left, right = barlines
    assert left.location == "left"
    assert left.repeat is not None and left.repeat.direction == "forward"
    assert left.repeat.winged == "straight"
    assert right.style == "light-heavy"
    assert right.repeat is not None and right.repeat.times == 3
    assert right.ending is not None and right.ending.number == "1,2"
    assert right.ending.type == "stop"
    assert right.fermata == "normal"


def test_non_numeric_repeat_times_is_dropped() -> None:
    body = whole_note() + '<barline><repeat direction="backward" times="many"/></barline>'
    score = score_from_musicxml(wrap(measure(body)))
    assert score.parts[0].measures[0].barlines[0].repeat.times is None


def test_unknown_repeat_direction_is_dropped() -> None:
    body = whole_note() + '<barline><repeat direction="sideways"/></barline>'
    score = score_from_musicxml(wrap(measure(body)))
    assert score.parts[0].measures[0].barlines[0].repeat is None


# ------------------------------------------------------------------ harmony
def test_harmony_with_bass_and_offset_is_imported() -> None:
    body = (
        "<harmony placement='below'><root><root-step>D</root-step><root-alter>-1</root-alter></root>"
        "<kind text='m7'>minor-seventh</kind>"
        "<bass><bass-step>F</bass-step><bass-alter>1</bass-alter></bass>"
        "<offset>960</offset><staff>1</staff></harmony>" + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body)))
    harmony = score.parts[0].measures[0].harmonies[0]
    assert harmony.root_step == "D"
    assert harmony.root_alter == -1
    assert harmony.kind == "minor-seventh"
    assert harmony.kind_text == "m7"
    assert harmony.bass_step == "F"
    assert harmony.bass_alter == 1
    assert harmony.offset == "1/2"
    assert harmony.placement == "below"


def test_harmony_without_a_root_is_skipped() -> None:
    body = "<harmony><kind>major</kind></harmony>" + whole_note()
    score = score_from_musicxml(wrap(measure(body)))
    assert score.parts[0].measures[0].harmonies == []


# ------------------------------------------------------------- figured bass
def test_figured_bass_with_prefix_suffix_and_duration_is_imported() -> None:
    body = (
        '<figured-bass parentheses="yes"><figure><prefix>sharp</prefix>'
        "<figure-number>6</figure-number><suffix>slash</suffix></figure>"
        "<figure><figure-number>4</figure-number><extend/></figure>"
        "<duration>960</duration></figured-bass>" + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body)))
    figure = score.parts[0].measures[0].figured_bass[0]
    assert figure.parentheses is True
    assert figure.duration == "1/2"
    assert figure.figures[0].prefix == "sharp"
    assert figure.figures[0].suffix == "slash"
    assert figure.figures[1].extend is True


def test_empty_figured_bass_is_skipped() -> None:
    body = "<figured-bass><figure/></figured-bass>" + whole_note()
    score = score_from_musicxml(wrap(measure(body)))
    assert score.parts[0].measures[0].figured_bass == []


# --------------------------------------------------------- instrument change
def test_instrument_change_is_imported_from_a_sound_element() -> None:
    part_list = """
      <score-part id="P1">
        <part-name>Reeds</part-name>
        <score-instrument id="P1-I1"><instrument-name>Clarinet in B-flat</instrument-name>
          <instrument-sound>wind.reed.clarinet.bflat</instrument-sound></score-instrument>
        <score-instrument id="P1-I2"><instrument-name>Bass Clarinet in B-flat</instrument-name>
          <instrument-sound>wind.reed.clarinet.bass</instrument-sound></score-instrument>
      </score-part>
    """
    body = (
        "<direction><direction-type><words>to Bass Clarinet</words></direction-type>"
        '<offset>960</offset><staff>1</staff><sound><instrument id="P1-I2"/></sound>'
        "</direction>" + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body), part_list=part_list))
    change = score.parts[0].measures[0].instrument_changes[0]
    assert change.instrument_id == "bass-clarinet"
    assert change.instrument_sound == "wind.reed.clarinet.bass"
    assert change.transpose is not None
    assert change.transpose.total_chromatic() == -14
    assert change.offset == "1/2"


def test_instrument_change_with_an_unknown_instrument_keeps_the_name() -> None:
    part_list = """
      <score-part id="P1">
        <part-name>Reeds</part-name>
        <score-instrument id="P1-I1"><instrument-name>A</instrument-name></score-instrument>
        <score-instrument id="P1-I2"><instrument-name>Ondes Martenot</instrument-name>
        </score-instrument>
      </score-part>
    """
    body = (
        "<direction><direction-type><words>change</words></direction-type>"
        '<sound><instrument id="P1-I2"/></sound></direction>' + whole_note()
    )
    score = score_from_musicxml(wrap(measure(body), part_list=part_list))
    change = score.parts[0].measures[0].instrument_changes[0]
    assert change.instrument_name == "Ondes Martenot"
    assert change.transpose is None


OBOE_AND_COR_ANGLAIS = """
  <score-part id="P1">
    <part-name>Oboe</part-name>
    <score-instrument id="P1-I1"><instrument-name>Oboe</instrument-name>
      <instrument-sound>wind.reed.oboe</instrument-sound></score-instrument>
    <score-instrument id="P1-I2"><instrument-name>English Horn</instrument-name>
      <instrument-sound>wind.reed.english-horn</instrument-sound></score-instrument>
  </score-part>
"""


def test_an_instrument_change_exported_by_musescore_is_a_change() -> None:
    """MuseScore writes the change as a <sound> in the measure and its text beside it.

    The bar's <transpose> is the new instrument's: read as the part's, the oboe
    bar before it would sound a fifth low.
    """
    first = measure(
        '<note><pitch><step>C</step><octave>5</octave></pitch><duration>1920</duration>'
        '<instrument id="P1-I1"/><voice>1</voice><type>whole</type></note>')
    second = """
    <measure number="2">
      <attributes><transpose><diatonic>-4</diatonic><chromatic>-7</chromatic></transpose></attributes>
      <sound><instrument-change id="P1-I2">
        <instrument-sound>wind.reed.english-horn</instrument-sound></instrument-change></sound>
      <direction placement="above"><direction-type>
        <words font-style="italic">English Horn</words></direction-type></direction>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>1920</duration>
        <instrument id="P1-I2"/><voice>1</voice><type>whole</type></note>
    </measure>
    """
    part = score_from_musicxml(wrap(first + second, part_list=OBOE_AND_COR_ANGLAIS)).parts[0]
    assert part.transpose is None
    change = part.measures[1].instrument_changes[0]
    assert (change.instrument_id, change.offset) == ("english-horn", "0/1")
    assert change.transpose is not None and change.transpose.chromatic == -7
    assert part.measures[1].directions == []


def test_a_change_inside_a_bar_takes_the_transposition_written_there() -> None:
    body = (
        '<note><pitch><step>C</step><octave>5</octave></pitch><duration>960</duration>'
        '<voice>1</voice><type>half</type></note>'
        '<attributes><transpose><diatonic>-4</diatonic><chromatic>-7</chromatic></transpose>'
        '</attributes>'
        '<sound><instrument-change id="P1-I2"/></sound>'
        '<direction><direction-type><words>To English Horn</words></direction-type></direction>'
        '<direction><direction-type><words>dolce</words></direction-type></direction>'
        '<note><pitch><step>D</step><octave>5</octave></pitch><duration>960</duration>'
        '<voice>1</voice><type>half</type></note>'
    )
    part = score_from_musicxml(wrap(measure(body), part_list=OBOE_AND_COR_ANGLAIS)).parts[0]
    assert part.transpose is None
    change = part.measures[0].instrument_changes[0]
    assert change.offset == "1/2"
    assert change.transpose is not None and change.transpose.chromatic == -7
    # the change's own words go with it; other words at the same place stay
    assert [item.value for item in part.measures[0].directions] == ["dolce"]


def test_a_change_written_in_a_direction_in_musicxml_4_is_read() -> None:
    body = (
        '<direction><direction-type><words>English Horn</words></direction-type>'
        '<staff>1</staff><sound><instrument-change id="P1-I2"/></sound></direction>'
        + whole_note()
    )
    part = score_from_musicxml(wrap(measure(body), part_list=OBOE_AND_COR_ANGLAIS)).parts[0]
    assert [item.instrument_id for item in part.measures[0].instrument_changes] == ["english-horn"]
    assert part.measures[0].directions == []


# ------------------------------------------------------------------ archives
def test_mxl_with_a_custom_root_name(tmp_path: Path) -> None:
    xml = wrap(measure(whole_note()))
    target = tmp_path / "custom.mxl"
    write_mxl(xml, target, root_name="deep/score.musicxml")
    assert b"score-partwise" in read_musicxml_or_mxl(target)
    assert load_musicxml(target).parts[0].id == "P1"


def test_plain_file_is_read_directly(tmp_path: Path) -> None:
    target = tmp_path / "plain.musicxml"
    target.write_text(wrap(measure(whole_note())), encoding="utf-8")
    assert load_musicxml(target, document_id="explicit").document_id == "explicit"


def test_namespaced_documents_are_accepted() -> None:
    xml = """<?xml version="1.0"?>
    <score-partwise xmlns="http://www.musicxml.org/ns" version="4.0">
      <part-list><score-part id="P1"><part-name>A</part-name></score-part></part-list>
      <part id="P1"><measure number="1">
        <attributes><divisions>480</divisions></attributes>
        <note><rest measure="yes"/><duration>1920</duration><voice>1</voice>
        <type>whole</type></note>
      </measure></part>
    </score-partwise>
    """
    score = score_from_musicxml(xml)
    assert score.parts[0].id == "P1"


def test_generated_document_id_is_unique() -> None:
    xml = wrap(measure(whole_note()))
    first = score_from_musicxml(xml)
    second = score_from_musicxml(xml)
    assert first.document_id != second.document_id
    assert first.document_id.startswith("imported-")


def test_a_note_written_without_a_type_is_drawn_from_its_duration() -> None:
    """MusicXML makes <type> optional: a 3/8 note is a dotted quarter, and exports."""
    notes = (
        "<note><pitch><step>C</step><octave>5</octave></pitch>"
        "<duration>720</duration><voice>1</voice></note>"
        "<note><pitch><step>D</step><octave>5</octave></pitch>"
        "<duration>240</duration><voice>1</voice></note>"
        "<note><pitch><step>E</step><octave>5</octave></pitch>"
        "<duration>960</duration><voice>1</voice><type>half</type></note>"
        '<backup><duration>1920</duration></backup>'
        '<note print-object="no"><rest/><duration>720</duration><voice>2</voice></note>'
    )
    score = score_from_musicxml(wrap(measure(notes)))
    first, second, third = [e for e in score.parts[0].measures[0].events if e.voice == 1]
    (hidden,) = [e for e in score.parts[0].measures[0].events
                 if e.voice == 2 and e.duration == "3/8"]
    assert (hidden.notated_duration, hidden.dots) == ("1/4", 1)
    assert (first.notated_duration, first.dots) == ("1/4", 1)
    assert second.notated_duration is None and second.dots == 0   # a plain eighth
    assert third.notated_duration == "1/2"
    assert "<type>quarter</type>" in score_to_musicxml(score)


# --------------------------------------------------------------------- keys
def test_each_part_opens_in_its_own_key() -> None:
    """A B-flat clarinet in a C major score prints D major, and keeps it."""
    def part(part_id: str, fifths: int) -> str:
        return (f'<part id="{part_id}"><measure number="1"><attributes>'
                f"<divisions>480</divisions><key><fifths>{fifths}</fifths></key>"
                f"</attributes>{whole_note()}</measure></part>")

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Flute</part-name></score-part>
    <score-part id="P2"><part-name>Clarinet in B-flat</part-name></score-part>
  </part-list>
  {part("P1", 0)}{part("P2", 2)}
</score-partwise>
"""
    score = score_from_musicxml(xml)
    assert score.default_key.fifths == 0
    assert [item.default_key.fifths for item in score.parts] == [0, 2]
