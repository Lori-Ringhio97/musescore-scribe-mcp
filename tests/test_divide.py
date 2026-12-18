"""Giving each player of a shared desk a staff of their own."""

from __future__ import annotations

import json
import zipfile
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.score.divide import (
    Desk,
    DivideError,
    Player,
    desk_sides,
    divide_desk,
    divide_staff,
    endpoints,
    is_grace,
    rest_run,
    walk,
    widen_brackets,
    written_duration,
)

HORNS = Desk(
    upper=Player("Corno 1", "Cor. 1", words=("1.",)),
    lower=Player("Corno 2", "Cor. 2", words=("2.",)),
)


def chord(pitches: tuple[int, ...], duration: str = "quarter", extra: str = "") -> str:
    notes = "".join(f"<Note><pitch>{p}</pitch><tpc>14</tpc></Note>" for p in pitches)
    return f"<Chord><durationType>{duration}</durationType>{extra}{notes}</Chord>"


def rest(duration: str = "quarter") -> str:
    return f"<Rest><durationType>{duration}</durationType></Rest>"


def measure(*voices: str) -> str:
    return "<Measure>" + "".join(f"<voice>{body}</voice>" for body in voices) + "</Measure>"


def part(ident: str, name: str, *, bracket: str = "", barline: str = "",
         port: int = 0, channel: int = 0, instrument: str = "horn") -> str:
    return (
        f'<Part id="{ident}">'
        f"<Staff><StaffType group=\"pitched\"><name>stdNormal</name></StaffType>"
        f"{bracket}{barline}</Staff>"
        f"<trackName>{name}</trackName>"
        f'<Instrument id="{instrument}"><longName>{name}</longName>'
        f"<shortName>{name}</shortName><trackName>{name}</trackName>"
        f"<instrumentId>brass.french-horn</instrumentId>"
        f'<Channel name="open"><program value="60"/>'
        f"<midiPort>{port}</midiPort><midiChannel>{channel}</midiChannel></Channel>"
        f"</Instrument></Part>"
    )


def score(desk_measures: list[str], *, others: int = 1,
          bracket_span: int | None = None, barline: str = "") -> ET.ElementTree:
    """A score whose first staff is the shared desk."""
    bracket = f'<bracket type="0" span="{bracket_span}" col="0"/>' if bracket_span else ""
    parts = [part("1", "Corno 1.2", bracket=bracket, barline=barline)]
    staves = ['<Staff id="1">' + "".join(desk_measures) + "</Staff>"]
    for index in range(2, others + 2):
        parts.append(part(str(index), f"Other {index}", port=0, channel=index))
        staves.append(
            f'<Staff id="{index}">'
            + "".join(measure(rest("measure")) for _ in desk_measures)
            + "</Staff>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<museScore version="4.70"><Score><Division>480</Division>'
        + "".join(parts) + "".join(staves) + "</Score></museScore>"
    )
    return ET.ElementTree(ET.fromstring(body))


def pitches(staff: ET.Element, bar: int) -> list[list[int]]:
    found = staff.findall("Measure")[bar - 1]
    return [[int(n.findtext("pitch") or 0) for n in ch.findall("Note")]
            for ch in found.iter("Chord")]


def divided(tree: ET.ElementTree) -> tuple[ET.Element, ET.Element]:
    score_el = tree.getroot().find("Score")
    staves = [s for s in score_el.findall("Staff") if s.get("id")]
    return staves[0], staves[1]


# ------------------------------------------------------------ the conventions
def test_a_two_note_chord_is_the_pair_divided() -> None:
    tree = score([measure(chord((65, 57)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(upper, 1) == [[65]]
    assert pitches(lower, 1) == [[57]]


def test_a_chord_of_three_keeps_every_note() -> None:
    tree = score([measure(chord((50, 54, 60)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(upper, 1) == [[54, 60]]
    assert pitches(lower, 1) == [[50]]
    assert report.thick == [1]


def test_the_middle_note_can_go_to_the_lower_staff() -> None:
    tree = score([measure(chord((50, 54, 60)))])
    divide_staff(tree, staff_id="1", desk=replace(HORNS, middle="lower"))
    upper, lower = divided(tree)
    assert pitches(upper, 1) == [[60]]
    assert pitches(lower, 1) == [[50, 54]]


def test_two_voices_are_the_pair_divided() -> None:
    tree = score([measure(chord((70,)), chord((57,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(upper, 1) == [[70]]
    assert pitches(lower, 1) == [[57]]


def test_a_single_note_with_nothing_said_is_a_unison() -> None:
    tree = score([measure(chord((65,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(upper, 1) == [[65]]
    assert pitches(lower, 1) == [[65]]


def test_a_word_hands_the_line_to_one_player() -> None:
    word = "<StaffText><text>1.</text></StaffText>"
    tree = score([measure(word + chord((65,))), measure(chord((67,)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(upper, 1) == [[65]] and pitches(upper, 2) == [[67]]
    assert pitches(lower, 1) == [] and pitches(lower, 2) == []
    assert report.upper_alone == [1, 2]


def test_a_word_can_hand_the_line_to_the_lower_player() -> None:
    """On a mixed desk the word is the instrument's own name."""
    desk = Desk(
        upper=Player("Trombone 3", "Trbn. 3"),
        lower=Player("Tuba", "Tb.", words=("Tuba",)),
    )
    word = "<StaffText><text>Tuba</text></StaffText>"
    tree = score([measure(word + chord((42,)))])
    report = divide_staff(tree, staff_id="1", desk=desk)
    upper, lower = divided(tree)
    assert pitches(upper, 1) == []
    assert pitches(lower, 1) == [[42]]
    assert report.lower_alone == [1]


def test_a2_puts_both_players_back() -> None:
    alone = "<StaffText><text>1.</text></StaffText>"
    both = "<StaffText><text>a2</text></StaffText>"
    tree = score([measure(alone + chord((65,))), measure(both + chord((67,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    _upper, lower = divided(tree)
    assert pitches(lower, 1) == []
    assert pitches(lower, 2) == [[67]]


def test_a_chord_puts_both_players_back() -> None:
    """Two notes on the page are two players, whatever a word said earlier."""
    alone = "<StaffText><text>1.</text></StaffText>"
    tree = score([measure(alone + chord((65,)) + chord((67, 60)) + chord((62,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    _upper, lower = divided(tree)
    assert pitches(lower, 1) == [[60], [62]]


def test_a_voice_of_rests_means_that_player_is_tacet() -> None:
    tree = score([measure(rest("measure"), chord((57,)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(upper, 1) == []
    assert pitches(lower, 1) == [[57]]
    assert report.lower_alone == [1]
    assert any("upper tacet" in line for line in report.notes)


def test_a_silent_player_gets_one_whole_bar_rest() -> None:
    word = "<StaffText><text>1.</text></StaffText>"
    tree = score([measure(word + chord((65,), "eighth") + chord((67,), "eighth")
                          + rest("half"))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    _upper, lower = divided(tree)
    rests = lower.findall("Measure")[0].iter("Rest")
    kinds = [item.findtext("durationType") for item in rests]
    assert kinds == ["measure"]


def test_the_word_itself_is_dropped_from_both_staves() -> None:
    word = "<StaffText><text>1.</text></StaffText>"
    both = "<StaffText><text>a2</text></StaffText>"
    tree = score([measure(word + chord((65,))), measure(both + chord((67,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    for staff in (upper, lower):
        assert list(staff.iter("StaffText")) == []


def test_an_unwritten_word_can_be_supplied() -> None:
    """The page prints ``1.`` where the transcription never recorded it."""
    desk = Desk(upper=HORNS.upper, lower=HORNS.lower,
                unwritten={1: (Fraction(1, 4), "upper")})
    tree = score([measure(chord((65,)) + chord((67,)))])
    divide_staff(tree, staff_id="1", desk=desk)
    _upper, lower = divided(tree)
    assert pitches(lower, 1) == [[65]]


# ------------------------------------------------------------------ the marks
def test_a_mark_bound_to_one_voice_stays_there() -> None:
    loud = ('<Dynamic><subtype>ff</subtype>'
            "<voiceAssignment>currentVoiceOnly</voiceAssignment></Dynamic>")
    tree = score([measure(chord((70,)), loud + chord((57,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert [d.findtext("subtype") for d in upper.iter("Dynamic")] == []
    assert [d.findtext("subtype") for d in lower.iter("Dynamic")] == ["ff"]


def test_a_mark_that_speaks_for_the_desk_reaches_both() -> None:
    loud = "<Dynamic><subtype>mf</subtype></Dynamic>"
    tree = score([measure(loud + chord((70,)), chord((57,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert [d.findtext("subtype") for d in upper.iter("Dynamic")] == ["mf"]
    assert [d.findtext("subtype") for d in lower.iter("Dynamic")] == ["mf"]


def test_a_mark_arriving_after_a_player_has_stopped_is_not_copied() -> None:
    late = "<Expression><text>espr.</text></Expression>"
    tree = score([measure(chord((70,)) + late + chord((72,)),
                          chord((57,)) + rest())])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert len(list(upper.iter("Expression"))) == 1
    assert list(lower.iter("Expression")) == []


# ----------------------------------------------------------------- the cursor
def test_a_grace_note_takes_no_time_from_the_bar() -> None:
    grace = chord((60,), "16th", extra="<grace16/>")
    voice = ET.fromstring(f"<voice>{grace}{chord((65,), 'half')}</voice>")
    where = [position for position, element, _ in walk(voice, Fraction(1, 2))
             if element.tag == "Chord"]
    assert where == [Fraction(0), Fraction(0)]


def test_a_grace_note_is_recognised_by_any_of_its_tags() -> None:
    for tag in ("grace16", "grace16after", "acciaccatura", "appoggiatura"):
        element = ET.fromstring(f"<Chord><{tag}/></Chord>")
        assert is_grace(element)
    assert not is_grace(ET.fromstring("<Chord/>"))


def test_a_tuplet_scales_what_follows_it() -> None:
    body = ("<Tuplet><normalNotes>2</normalNotes><actualNotes>3</actualNotes></Tuplet>"
            + chord((60,), "eighth") + chord((62,), "eighth") + chord((64,), "eighth")
            + "<endTuplet/>")
    voice = ET.fromstring(f"<voice>{body}</voice>")
    where = [position for position, element, _ in walk(voice, Fraction(1, 2))
             if element.tag == "Chord"]
    assert where == [Fraction(0), Fraction(1, 12), Fraction(1, 6)]


def test_a_dotted_note_carries_its_dots() -> None:
    element = ET.fromstring("<Chord><dots>1</dots><durationType>quarter</durationType></Chord>")
    assert written_duration(element, Fraction(1, 2), Fraction(1)) == Fraction(3, 8)


def test_a_late_voice_is_given_the_rests_it_needs() -> None:
    """Alone on a staff, a ``<location>`` skip has to become real rests."""
    tree = score([measure(rest("measure"),
                          "<location><fractions>1/8</fractions></location>"
                          + chord((57,), "eighth"))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    _upper, lower = divided(tree)
    first = lower.findall("Measure")[0]
    assert list(first.find("voice"))[0].tag == "Rest"
    assert list(first.iter("location")) == []


def _pitches(staff_measure) -> list[str]:
    out = []
    for element in staff_measure.find("voice"):
        if element.tag == "Chord":
            out.append(element.findtext("Note/pitch"))
        elif element.tag == "Rest":
            out.append("r")
    return out


def test_where_voice_2_stops_without_rests_both_play_the_line() -> None:
    """Voice 2 ends early and the page draws no rest: the pickup that follows
    is one line, played by both players."""
    tree = score([measure(chord((76,)) + rest() + chord((69,)) + chord((71,)),
                          chord((73,)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert _pitches(upper.findall("Measure")[0]) == ["76", "r", "69", "71"]
    assert _pitches(lower.findall("Measure")[0]) == ["73", "r", "69", "71"]
    assert any("both play" in note for note in report.notes)


def test_a_stretch_voice_2_leaves_empty_is_played_by_both_and_its_rests_kept() -> None:
    """Nothing in voice 2 on the first beat, a rest after it: the second player
    plays the first beat with the first and rests where the rest is written."""
    tree = score([measure(chord((76,)) + rest() + chord((69,)) + chord((71,)),
                          "<location><fractions>1/4</fractions></location>"
                          + rest() + rest("half"))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    _upper, lower = divided(tree)
    assert _pitches(lower.findall("Measure")[0]) == ["76", "r", "r"]


def test_a_stretch_the_first_voice_cannot_fill_exactly_is_written_as_rests() -> None:
    tree = score([measure(chord((76,), "half") + chord((69,), "half"),
                          "<location><fractions>1/4</fractions></location>"
                          + chord((60,)) + rest("half"))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    _upper, lower = divided(tree)
    assert _pitches(lower.findall("Measure")[0]) == ["r", "60", "r"]


def test_rests_fill_a_length_exactly() -> None:
    kinds = [(item.findtext("durationType"), item.findtext("dots"))
             for item in rest_run(Fraction(3, 8))]
    assert kinds == [("quarter", "1")]
    assert [item.findtext("durationType") for item in rest_run(Fraction(5, 8))] == [
        "half", "eighth"]


def test_a_length_no_rest_can_fill_is_refused() -> None:
    with pytest.raises(DivideError):
        rest_run(Fraction(1, 128))


# ------------------------------------------------------------- the score body
def test_the_staves_are_renumbered_and_stay_contiguous() -> None:
    tree = score([measure(chord((65, 57)))], others=3)
    divide_staff(tree, staff_id="1", desk=HORNS)
    score_el = tree.getroot().find("Score")
    ids = [s.get("id") for s in score_el.findall("Staff") if s.get("id")]
    assert ids == ["1", "2", "3", "4", "5"]


def test_the_new_part_takes_an_unused_id_and_sits_next_to_its_partner() -> None:
    tree = score([measure(chord((65, 57)))], others=2)
    divide_staff(tree, staff_id="1", desk=HORNS)
    parts = tree.getroot().find("Score").findall("Part")
    ids = [p.get("id") for p in parts]
    assert len(set(ids)) == len(ids)
    assert [p.findtext("trackName") for p in parts][:2] == ["Corno 1", "Corno 2"]


def test_a_bracket_that_spanned_the_desk_is_widened() -> None:
    tree = score([measure(chord((65, 57)))], others=2, bracket_span=3)
    divide_staff(tree, staff_id="1", desk=HORNS)
    parts = tree.getroot().find("Score").findall("Part")
    spans = [b.get("span") for p in parts for b in p.find("Staff").findall("bracket")]
    assert spans == ["4"]


def test_a_bracket_belonging_to_an_earlier_part_is_widened_too() -> None:
    """The brace is written on the part it starts at, not the one being split."""
    tree = score([measure(chord((65,)))], others=2)
    parts = tree.getroot().find("Score").findall("Part")
    ET.SubElement(parts[0].find("Staff"), "bracket", {"type": "0", "span": "3"})
    widen_brackets(parts, seat=1)
    assert parts[0].find("Staff").find("bracket").get("span") == "4"


def test_a_bracket_that_ended_before_the_desk_is_left_alone() -> None:
    tree = score([measure(chord((65,)))], others=2)
    parts = tree.getroot().find("Score").findall("Part")
    ET.SubElement(parts[0].find("Staff"), "bracket", {"type": "0", "span": "1"})
    widen_brackets(parts, seat=1)
    assert parts[0].find("Staff").find("bracket").get("span") == "1"


def test_the_barline_joins_the_pair_and_keeps_the_desk_reach() -> None:
    tree = score([measure(chord((65, 57)))], others=2,
                 barline="<barLineSpan>1</barLineSpan>")
    divide_staff(tree, staff_id="1", desk=HORNS)
    parts = tree.getroot().find("Score").findall("Part")
    reach = [p.find("Staff").findtext("barLineSpan") for p in parts[:2]]
    assert reach == ["1", "1"]


def test_a_desk_that_did_not_join_its_neighbour_still_does_not() -> None:
    tree = score([measure(chord((65, 57)))], others=2)
    divide_staff(tree, staff_id="1", desk=HORNS)
    parts = tree.getroot().find("Score").findall("Part")
    assert [p.find("Staff").findtext("barLineSpan") for p in parts[:2]] == ["1", None]


def test_the_new_part_does_not_share_a_midi_channel() -> None:
    tree = score([measure(chord((65, 57)))], others=3)
    divide_staff(tree, staff_id="1", desk=HORNS)
    seats = []
    for p in tree.getroot().find("Score").findall("Part"):
        for channel in p.find("Instrument").findall("Channel"):
            seats.append((channel.findtext("midiPort"), channel.findtext("midiChannel")))
    assert len(set(seats)) == len(seats)


def test_the_upper_player_keeps_the_desks_own_channel() -> None:
    """The mixer binds a track to a part id; moving it swaps the sounds."""
    tree = score([measure(chord((65, 57)))], others=2)
    divide_staff(tree, staff_id="1", desk=HORNS)
    first = tree.getroot().find("Score").findall("Part")[0]
    channel = first.find("Instrument").find("Channel")
    assert (channel.findtext("midiPort"), channel.findtext("midiChannel")) == ("0", "0")


def test_the_element_ids_of_the_copy_do_not_collide() -> None:
    tree = score([measure(chord((65, 57)))], others=1)
    staff = [s for s in tree.getroot().find("Score").findall("Staff") if s.get("id")][0]
    ET.SubElement(staff.find("Measure").find("voice").find("Chord"), "eid").text = "x"
    divide_staff(tree, staff_id="1", desk=HORNS)
    everything = [e.text for e in tree.getroot().iter("eid")]
    assert len(set(everything)) == len(everything)


def test_a_player_can_be_given_a_different_instrument() -> None:
    desk = Desk(upper=Player("Trombone 3", "Trbn. 3"),
                lower=Player("Tuba", "Tb.", instrument="tuba"))
    tree = score([measure(chord((50, 38)))], others=1)
    divide_staff(tree, staff_id="1", desk=desk)
    lower = tree.getroot().find("Score").findall("Part")[1]
    instrument = lower.find("Instrument")
    assert instrument.get("id") == "tuba"
    assert instrument.findtext("instrumentId") == "brass.tuba"
    assert instrument.findtext("clef") == "F"
    assert instrument.find("Channel").find("program").get("value") == "58"


def test_an_unknown_staff_is_refused_by_name() -> None:
    tree = score([measure(chord((65,)))], others=1)
    with pytest.raises(DivideError, match="no staff 9"):
        divide_staff(tree, staff_id="9", desk=HORNS)


# ------------------------------------------------------------------ the file
def _archive(tmp_path: Path, tree: ET.ElementTree) -> Path:
    source = tmp_path / "desk.mscz"
    with zipfile.ZipFile(source, "w") as out:
        out.writestr("score.mscx", ET.tostring(tree.getroot(), encoding="unicode"))
        out.writestr("audiosettings.json",
                     json.dumps({"tracks": [{"partId": "1", "instrumentId": "horn"}]}))
    return source


def test_dividing_a_file_writes_a_playable_archive(tmp_path: Path) -> None:
    source = _archive(tmp_path, score([measure(chord((65, 57)))], others=1))
    target = tmp_path / "out.mscz"
    report = divide_desk(source, target, staff_id="1", desk=HORNS)
    assert target.exists()
    with zipfile.ZipFile(target) as archive:
        assert set(archive.namelist()) == {"score.mscx", "audiosettings.json"}
        body = ET.fromstring(archive.read("score.mscx"))
        mixer = json.loads(archive.read("audiosettings.json"))
    staves = [s for s in body.find("Score").findall("Staff") if s.get("id")]
    assert len(staves) == 3
    assert [t["partId"] for t in mixer["tracks"]] == ["1", "3"]
    assert "2 bars divided" not in report.summary()


def test_a_part_made_from_the_desk_is_left_out_and_the_others_kept(
        tmp_path: Path) -> None:
    """A .mscz whose parts were made holds their .mscx under Excerpts/ too.

    The score is the one at the top. The desk's own part showed both players on
    one staff and is dropped; another instrument's part is untouched.
    """
    tree = score([measure(chord((65, 57)))], others=1)
    for ident, eid in (("1", "DESK"), ("2", "OTHER")):
        staff = next(item for item in tree.getroot().find("Score").findall("Part")
                     if item.get("id") == ident).find("Staff")
        ET.SubElement(staff, "eid").text = eid

    def excerpt(link: str) -> str:
        return ('<museScore version="4.70"><Score><Part id="1"><Staff>'
                f"<eid>X</eid><linkedTo>{link}</linkedTo></Staff></Part>"
                "</Score></museScore>")

    rootfiles = "".join(f'<rootfile full-path="{name}"/>' for name in (
        "score.mscx", "Excerpts/1_Corno/1_Corno.mscx", "Excerpts/2_Other/2_Other.mscx"))
    source = tmp_path / "parts.mscz"
    with zipfile.ZipFile(source, "w") as out:
        out.writestr("score.mscx", ET.tostring(tree.getroot(), encoding="unicode"))
        out.writestr("Excerpts/1_Corno/1_Corno.mscx", excerpt("DESK"))
        out.writestr("Excerpts/1_Corno/1_Corno.mss", "<museScore/>")
        out.writestr("Excerpts/2_Other/2_Other.mscx", excerpt("OTHER"))
        out.writestr("META-INF/container.xml",
                     f"<container><rootfiles>{rootfiles}</rootfiles></container>")
    target = tmp_path / "out.mscz"
    report = divide_desk(source, target, staff_id="1", desk=HORNS)
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
        container = archive.read("META-INF/container.xml").decode()
        body = ET.fromstring(archive.read("score.mscx"))
    assert names == {"score.mscx", "Excerpts/2_Other/2_Other.mscx",
                     "META-INF/container.xml"}
    assert "1_Corno" not in container and "2_Other" in container
    assert len([s for s in body.find("Score").findall("Staff") if s.get("id")]) == 3
    assert any("1_Corno" in note for note in report.notes)


def test_a_collapsed_multi_bar_rest_is_not_counted_as_a_bar() -> None:
    """A file saved with multi-bar rests shown holds each one as one more
    <Measure>; the bars after it keep their own numbers."""
    collapsed = ("<Measure><multiMeasureRest>2</multiMeasureRest>"
                 "<voice><Rest><durationType>measure</durationType></Rest></voice></Measure>")
    bars = [measure(rest("measure")), collapsed, measure(rest("measure")),
            measure(chord((65,)), chord((57,)))]
    tree = score(bars, others=1)
    other = tree.getroot().find("Score").findall("Staff")[1]
    for item in list(other):
        other.remove(item)
    for body in (measure(rest("measure")), collapsed, measure(rest("measure")),
                 measure(rest("measure"))):
        other.append(ET.fromstring(body))
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    assert report.together == [3]
    assert report.silent == [1, 2]
    staves = [s for s in tree.getroot().find("Score").findall("Staff") if s.get("id")]
    assert {len(s.findall("Measure")) for s in staves} == {3}
    assert any("collapsed" in note for note in report.notes)


def test_an_archive_without_a_score_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "empty.mscz"
    with zipfile.ZipFile(source, "w") as out:
        out.writestr("readme.txt", "no score here")
    with pytest.raises(DivideError, match="expected one score"):
        divide_desk(source, tmp_path / "out.mscz", staff_id="1", desk=HORNS)


def test_the_report_counts_what_it_did() -> None:
    word = "<StaffText><text>1.</text></StaffText>"
    tree = score([measure(chord((65, 57))), measure(word + chord((65,))),
                  measure(rest("measure"))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    assert report.together == [1]
    assert report.upper_alone == [2]
    assert report.silent == [3]
    assert "1 bars divided" in report.summary()


def test_a_word_inside_a_two_voice_bar_still_governs_what_follows() -> None:
    """The engraver marks one player's entry while the other is still finishing."""
    word = "<StaffText><text>1.</text></StaffText>"
    tree = score([measure(rest("quarter") + word + chord((66,)),
                          chord((62,)) + rest("quarter")),
                  measure(chord((64,)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(upper, 1) == [[66]] and pitches(lower, 1) == [[62]]
    assert pitches(upper, 2) == [[64]] and pitches(lower, 2) == []
    assert report.upper_alone == [2]


def test_the_last_word_in_a_two_voice_bar_wins() -> None:
    alone = "<StaffText><text>1.</text></StaffText>"
    both = "<StaffText><text>a2</text></StaffText>"
    tree = score([measure(alone + chord((66,)) + both + chord((67,)),
                          chord((62,)) + rest("quarter")),
                  measure(chord((64,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    _upper, lower = divided(tree)
    assert pitches(lower, 2) == [[64]]


def test_a_replaced_instrument_gets_its_sounding_range() -> None:
    """MuseScore compares these against Note.pitch, which always sounds."""
    desk = Desk(upper=Player("Corno 1", "Cor. 1"),
                lower=Player("Clarinetto", "Cl.", instrument="bb-clarinet"))
    tree = score([measure(chord((65, 57)))], others=1)
    divide_staff(tree, staff_id="1", desk=desk)
    lower = tree.getroot().find("Score").findall("Part")[1].find("Instrument")
    assert lower.findtext("minPitchP") == "50"
    assert lower.findtext("maxPitchP") == "94"
    assert lower.findtext("transposeChromatic") == "-2"


# -------------------------------------------------------------- the spanners
def hairpin(*, to: tuple[int, str] | None = None,
            back: tuple[int, str] | None = None) -> str:
    """A crescendo hanging from the voice, by where its other end is."""
    body = '<Spanner type="HairPin">'
    if to is not None:
        body += ("<HairPin><subtype>0</subtype></HairPin><next><location>"
                 f"<measures>{to[0]}</measures><fractions>{to[1]}</fractions>"
                 "</location></next>")
    if back is not None:
        body += ("<prev><location>"
                 f"<measures>{back[0]}</measures><fractions>{back[1]}</fractions>"
                 "</location></prev>")
    return body + "</Spanner>"


def slur(*, to: tuple[int, str] | None = None,
         back: tuple[int, str] | None = None) -> str:
    """The same, for a slur, which hangs from the chord it leaves."""
    body = '<Spanner type="Slur">'
    if to is not None:
        body += ("<Slur/><next><location>"
                 f"<measures>{to[0]}</measures><fractions>{to[1]}</fractions>"
                 "</location></next>")
    if back is not None:
        body += ("<prev><location>"
                 f"<measures>{back[0]}</measures><fractions>{back[1]}</fractions>"
                 "</location></prev>")
    return body + "</Spanner>"


def spanners_of(staff: ET.Element) -> list[str]:
    return [node.get("type") or "?" for node in staff.iter("Spanner")]


def test_a_hairpin_inside_the_desks_own_bars_is_kept_by_both() -> None:
    tree = score([measure(hairpin(to=(1, "0")) + chord((65, 57))),
                  measure(hairpin(back=(-1, "0")) + chord((67, 59)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert spanners_of(upper) == ["HairPin", "HairPin"]
    assert spanners_of(lower) == ["HairPin", "HairPin"]
    assert not report.notes[:-1]          # only the note about the new part


def test_a_hairpin_that_starts_in_one_voice_is_not_left_half_drawn() -> None:
    """The error this pass exists to undo.

    The engraver prints the crescendo above the staff, for the first player;
    it starts in that player's voice and ends on a bar the two share. The
    shared bar hands its end to both, and without this the second player is
    left holding a hairpin that begins nowhere.
    """
    tree = score([measure(rest("quarter") + hairpin(to=(1, "-1/4")) + chord((66,)),
                          chord((62,)) + rest("quarter")),
                  measure(hairpin(back=(-1, "1/4")) + chord((64, 55)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert spanners_of(upper) == ["HairPin", "HairPin"]
    assert spanners_of(lower) == []
    assert any("b2" in line and "hairpin" in line for line in report.notes)


def test_a_dropped_spanner_names_the_player_that_lost_it() -> None:
    tree = score([measure(rest("quarter") + hairpin(to=(1, "-1/4")) + chord((66,)),
                          chord((62,)) + rest("quarter")),
                  measure(hairpin(back=(-1, "1/4")) + chord((64, 55)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    assert any("Corno 2" in line for line in report.notes)


def test_a_slur_from_one_voice_into_a_shared_bar_goes_to_that_player_only() -> None:
    tree = score([measure(chord((66,), extra=slur(to=(1, "0"))),
                          chord((62,), duration="eighth") + rest("eighth")),
                  measure(chord((64, 55), extra=slur(back=(-1, "0"))))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert spanners_of(upper) == ["Slur", "Slur"]
    assert spanners_of(lower) == []


def test_a_slur_wholly_inside_the_lower_voice_stays_with_the_lower_player() -> None:
    tree = score([measure(
        chord((66,)) + chord((67,)),
        chord((62,), extra=slur(to=(0, "1/4")))
        + chord((63,), extra=slur(back=(0, "-1/4"))))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert spanners_of(upper) == []
    assert spanners_of(lower) == ["Slur", "Slur"]


def test_a_tie_on_the_upper_note_leaves_no_stub_on_the_lower_staff() -> None:
    """A tie hangs from its note, so dividing the chord divides the tie."""
    tied = ('<Note><pitch>65</pitch><tpc>14</tpc>'
            '<Spanner type="Tie"><Tie/><next><location><measures>1</measures>'
            "<fractions>0</fractions></location></next></Spanner></Note>")
    back = ('<Note><pitch>65</pitch><tpc>14</tpc>'
            '<Spanner type="Tie"><prev><location><measures>-1</measures>'
            "<fractions>0</fractions></location></prev></Spanner></Note>")
    plain = "<Note><pitch>57</pitch><tpc>14</tpc></Note>"
    tree = score([
        f"<Measure><voice><Chord><durationType>quarter</durationType>{tied}{plain}</Chord></voice></Measure>",
        f"<Measure><voice><Chord><durationType>quarter</durationType>{back}{plain}</Chord></voice></Measure>",
    ])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert spanners_of(upper) == ["Tie", "Tie"]
    assert spanners_of(lower) == []


def test_a_spanner_pointing_at_nothing_is_dropped() -> None:
    tree = score([measure(hairpin(to=(4, "0")) + chord((65, 57)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert spanners_of(upper) == [] and spanners_of(lower) == []
    assert sum("hairpin" in line for line in report.notes) == 2


def test_endpoints_read_the_bar_and_beat_each_end_points_at() -> None:
    tree = score([measure(rest("quarter") + hairpin(to=(1, "-1/4")) + chord((66,))),
                  measure(hairpin(back=(-1, "1/4")) + chord((64,)))])
    staff = [s for s in tree.getroot().find("Score").findall("Staff") if s.get("id")][0]
    start, end = endpoints(staff)
    assert (start.role, start.here, start.there) == ("start", (1, Fraction(1, 4)), (2, Fraction(0)))
    assert (end.role, end.here, end.there) == ("end", (2, Fraction(0)), (1, Fraction(1, 4)))


# ------------------------------------------------- dynamics on the two sides
def dynamic(subtype: str, facing: str | None = None) -> str:
    where = f"<direction>{facing}</direction>" if facing else ""
    return f"<Dynamic><subtype>{subtype}</subtype>{where}</Dynamic>"


def marks_of(staff: ET.Element, bar: int) -> list[str]:
    found = staff.findall("Measure")[bar - 1]
    return [node.findtext("subtype") or "" for node in found.iter("Dynamic")]


def test_a_dynamic_above_and_one_below_are_one_for_each_player() -> None:
    """How an engraver writes two dynamics on one staff: the upper player's
    over the staff, the lower player's under it."""
    tree = score([measure(
        dynamic("fz", "down") + chord((62,), duration="eighth")
        + dynamic("f", "up") + chord((66,), duration="eighth"))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert marks_of(upper, 1) == ["f"]
    assert marks_of(lower, 1) == ["fz"]


def test_the_same_reading_holds_when_the_bar_is_written_in_two_voices() -> None:
    tree = score([measure(
        rest("eighth") + dynamic("f", "up") + chord((66,), duration="eighth"),
        dynamic("fz", "down") + chord((62,), duration="eighth") + rest("eighth"))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert marks_of(upper, 1) == ["f"]
    assert marks_of(lower, 1) == ["fz"]


def test_a_dynamic_in_the_upper_voice_can_still_belong_to_the_lower_player() -> None:
    """Both dynamics sit in voice one in the file; only the side tells them
    apart, and the file is what an engraver's export looks like."""
    tree = score([measure(
        dynamic("fz", "down") + rest("eighth") + dynamic("f", "up")
        + chord((66,), duration="eighth"),
        chord((62,), duration="eighth") + rest("eighth"))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert marks_of(upper, 1) == ["f"]
    assert marks_of(lower, 1) == ["fz"]


def test_one_dynamic_alone_speaks_for_the_desk_whichever_side_it_is_on() -> None:
    """Below a bass staff is simply where a dynamic goes."""
    tree = score([measure(dynamic("f", "down") + chord((65, 57)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert marks_of(upper, 1) == ["f"]
    assert marks_of(lower, 1) == ["f"]


def test_two_dynamics_on_the_same_side_are_a_change_of_dynamic_not_a_pair() -> None:
    tree = score([measure(
        dynamic("p", "down") + chord((65, 57), duration="eighth")
        + dynamic("f", "down") + chord((67, 59), duration="eighth"))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert marks_of(upper, 1) == ["p", "f"]
    assert marks_of(lower, 1) == ["p", "f"]


def test_two_sides_at_one_moment_are_not_two_players() -> None:
    """A dynamic doubled above and below the same beat is one instruction."""
    tree = score([measure(dynamic("ff", "up") + dynamic("ff", "down")
                          + chord((65, 57)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert marks_of(upper, 1) == ["ff", "ff"]
    assert marks_of(lower, 1) == ["ff", "ff"]


def test_an_expression_is_not_read_by_its_side() -> None:
    """``cresc.`` under a staff whose dynamic is above is the usual engraving,
    not a second player."""
    words = "<Expression><direction>down</direction><text>cresc.</text></Expression>"
    tree = score([measure(dynamic("f", "up") + words + chord((65, 57)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert marks_of(upper, 1) == ["f"] and marks_of(lower, 1) == ["f"]
    assert len(list(lower.findall("Measure")[0].iter("Expression"))) == 1


def test_desk_sides_claims_nothing_it_cannot_read() -> None:
    body = ET.fromstring(measure(dynamic("f") + chord((65, 57))))
    assert desk_sides(body, Fraction(1)) == {}


# ------------------------------------------------------- the word, not the tag
def test_a_word_is_read_from_its_text_child_not_from_its_properties() -> None:
    """MuseScore writes a text element's properties as siblings of its wording,
    and no whitespace separates one child's text from the next: reading them all
    turns a printed ``1.`` into ``up11.``."""
    word = ('<StaffText><direction>up</direction><italic>1</italic>'
            '<offset x="-5.5" y="-3.04"/><text><i>1.</i></text></StaffText>')
    tree = score([measure(word + chord((65,))), measure(chord((67,)))])
    report = divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(upper, 2) == [[67]]
    assert pitches(lower, 2) == []
    assert report.upper_alone == [1, 2]
    assert not list(upper.iter("StaffText"))     # the instruction is dropped


def test_a_dressed_a2_still_puts_both_players_back() -> None:
    both = ('<StaffText><direction>up</direction><size>10</size>'
            '<text>a2</text></StaffText>')
    alone = "<StaffText><text>1.</text></StaffText>"
    tree = score([measure(alone + chord((65,))), measure(both + chord((67,)))])
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert pitches(lower, 2) == [[67]]


def test_a_plain_text_element_still_reads() -> None:
    from src.score.divide import text_of

    assert text_of(ET.fromstring("<StaffText>a2</StaffText>")) == "a2"
    assert text_of(ET.fromstring("<Expression><text><i>cresc.</i></text>"
                                 "</Expression>")) == "cresc."


# ---------------------------------------------------- a desk on the top staff
def _top_desk() -> ET.ElementTree:
    """A desk on the top staff: a pickup, a repeat, a break, a frame between bars,
    a rehearsal letter and a tempo the parts link to, and a spacer of its own."""
    tree = score([measure(chord((65, 57))), measure(chord((67, 60))),
                  measure(chord((69, 62)))], others=1)
    staff = tree.getroot().find("Score").find("Staff")
    first, second, third = staff.findall("Measure")
    first.set("len", "1/4")
    first.insert(0, ET.fromstring("<eid>M1</eid>"))     # before the voice
    second.insert(0, ET.fromstring("<startRepeat/>"))
    second.append(ET.fromstring("<endRepeat>2</endRepeat>"))
    second.append(ET.fromstring("<LayoutBreak><subtype>line</subtype></LayoutBreak>"))
    second.append(ET.fromstring("<vspacerDown>4</vspacerDown>"))
    voice = second.find("voice")
    voice.insert(0, ET.fromstring("<RehearsalMark><eid>RM</eid><text>A</text></RehearsalMark>"))
    voice.insert(1, ET.fromstring("<Tempo><eid>TE</eid><tempo>2</tempo><text>Allegro</text>"
                                  "</Tempo>"))
    staff.insert(list(staff).index(third), ET.fromstring("<HBox><eid>HB</eid><width>5</width>"
                                                        "</HBox>"))
    staff.insert(0, ET.fromstring("<VBox><eid>VB</eid><Text><style>title</style>"
                                  "<text>T</text></Text></VBox>"))
    return tree


def test_dividing_the_top_staff_keeps_what_the_whole_score_has_on_it() -> None:
    tree = _top_desk()
    divide_staff(tree, staff_id="1", desk=HORNS)
    upper, lower = divided(tree)
    assert [c.tag for c in upper] == ["VBox", "Measure", "Measure", "HBox", "Measure"]
    assert [c.tag for c in lower] == ["Measure", "Measure", "Measure"]
    one, two = upper.findall("Measure")[:2]
    low_one, low_two = lower.findall("Measure")[:2]
    # the pickup is a pickup on both staves
    assert one.get("len") == low_one.get("len") == "1/4"
    # the bar's own id, repeats and break stay with the upper staff, the spacer
    # belongs to each staff
    assert one.findtext("eid") == "M1" and low_one.find("eid") is None
    assert [c.tag for c in two] == ["startRepeat", "voice", "endRepeat", "LayoutBreak",
                                    "vspacerDown"]
    assert [c.tag for c in low_two] == ["voice", "vspacerDown"]
    # the score's marks are printed once, and keep the ids the parts link to
    assert two.find("voice/RehearsalMark/eid").text == "RM"
    assert two.find("voice/Tempo/eid").text == "TE"
    assert low_two.find(".//RehearsalMark") is None and low_two.find(".//Tempo") is None
    assert upper.find("VBox/eid").text == "VB" and upper.find("HBox/eid").text == "HB"
    # the notes' own ids are gone from both, as on any copy
    assert upper.find(".//Chord/eid") is None


def test_dividing_follows_the_staves_that_repeat_the_system_marks() -> None:
    tree = score([measure(chord((65, 57)))], others=2)
    body = tree.getroot().find("Score")
    body.insert(1, ET.fromstring('<SystemObjects><Instance staffId="1"/>'
                                 '<Instance staffId="3"/></SystemObjects>'))
    divide_staff(tree, staff_id="1", desk=HORNS)
    assert [i.get("staffId") for i in body.findall("SystemObjects/Instance")] == ["1", "4"]


def test_a_lower_instrument_not_in_the_catalog_is_a_divide_error() -> None:
    desk = replace(HORNS, lower=Player("Tuba", "Tb.", instrument="no-such-thing"))
    with pytest.raises(DivideError, match="no-such-thing"):
        divide_staff(score([measure(chord((65, 57)))]), staff_id="1", desk=desk)
    assert issubclass(DivideError, ValueError)     # reaches the client with its words


def test_a_file_that_is_not_a_mscz_is_a_divide_error(tmp_path: Path) -> None:
    source = tmp_path / "broken.mscz"
    source.write_text("not a zip")
    with pytest.raises(DivideError, match="not a readable MuseScore file"):
        divide_desk(source, tmp_path / "out.mscz", staff_id="1", desk=HORNS)


def test_a_failed_write_leaves_the_old_file_whole(tmp_path: Path, monkeypatch) -> None:
    source = _archive(tmp_path, score([measure(chord((65, 57)))]))
    target = tmp_path / "out.mscz"
    target.write_bytes(b"the file that was there")

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(zipfile.ZipFile, "write", broken)
    with pytest.raises(OSError, match="disk full"):
        divide_desk(source, target, staff_id="1", desk=HORNS)
    assert target.read_bytes() == b"the file that was there"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["desk.mscz", "out.mscz"]


def test_a_desk_imported_without_an_abbreviation_gets_one() -> None:
    """MuseScore writes no <shortName> for a part MusicXML gave no abbreviation."""
    tree = score([measure(chord((65, 57)))])
    instrument = tree.getroot().find("Score/Part/Instrument")
    instrument.remove(instrument.find("shortName"))
    divide_staff(tree, staff_id="1", desk=HORNS)
    parts = tree.getroot().find("Score").findall("Part")
    assert [p.findtext("Instrument/shortName") for p in parts[:2]] == ["Cor. 1", "Cor. 2"]
    assert [c.tag for c in parts[0].find("Instrument")][:2] == ["longName", "shortName"]
