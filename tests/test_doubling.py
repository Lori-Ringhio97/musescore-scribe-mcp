"""Giving an existing line to another instrument."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.instruments import get_instrument_profile
from src.score.doubling import (
    Doubling,
    DoublingError,
    Source,
    add_doubling_file,
    add_doublings,
    fifths_for,
    find_staff,
    retune,
)

#: tpc counts fifths from F flat, so 13-19 are the naturals F C G D A E B.
LETTERS = "FCGDAEB"
SEMITONE = {"F": 5, "C": 0, "G": 7, "D": 2, "A": 9, "E": 4, "B": 11}


def pitch_class(tpc: int) -> int:
    return (SEMITONE[LETTERS[(tpc - 13) % 7]] + (tpc - 13) // 7) % 12


def chord(pitches: tuple[int, ...], tpcs: tuple[int, ...] = (),
          duration: str = "quarter", extra: str = "") -> str:
    spelled = tpcs or tuple(14 for _ in pitches)
    notes = "".join(
        f"<Note><pitch>{p}</pitch><tpc>{t}</tpc><tpc2>{t}</tpc2>{extra}</Note>"
        for p, t in zip(pitches, spelled, strict=True)
    )
    return f"<Chord><durationType>{duration}</durationType>{notes}</Chord>"


def rest(duration: str = "measure") -> str:
    body = f"<durationType>{duration}</durationType>"
    if duration == "measure":
        body += "<duration>1/1</duration>"
    return f"<Rest>{body}</Rest>"


def measure(*body: str) -> str:
    return "<Measure><voice>" + "".join(body) + "</voice></Measure>"


def part(ident: str, name: str, *, bracket: str = "", channel: int = 0) -> str:
    return (
        f'<Part id="{ident}"><Staff><StaffType group="pitched">'
        f"<name>stdNormal</name></StaffType>{bracket}</Staff>"
        f"<trackName>{name}</trackName>"
        f'<Instrument id="oboe"><longName>{name}</longName>'
        f"<shortName>{name}</shortName><instrumentId>wind.reed.oboe</instrumentId>"
        f'<Channel name="normal"><program value="68"/><midiPort>0</midiPort>'
        f"<midiChannel>{channel}</midiChannel></Channel></Instrument></Part>"
    )


def score(staves: dict[str, list[str]], *, bracket_span: int | None = None) -> ET.ElementTree:
    """A score whose parts are named by the keys of ``staves``."""
    bracket = f'<bracket type="0" span="{bracket_span}" col="0"/>' if bracket_span else ""
    parts, bodies = [], []
    for index, (name, measures) in enumerate(staves.items(), 1):
        parts.append(part(str(index), name,
                          bracket=bracket if index == 1 else "", channel=index))
        bodies.append(f'<Staff id="{index}">' + "".join(measures) + "</Staff>")
    body = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<museScore version="4.70"><Score><Division>480</Division>'
            + "".join(parts) + "".join(bodies) + "</Score></museScore>")
    return ET.ElementTree(ET.fromstring(body))


def staff_named(tree: ET.ElementTree, name: str) -> ET.Element:
    root = tree.getroot().find("Score")
    seat = [p.findtext("trackName") for p in root.findall("Part")].index(name)
    return root.findall("Staff")[seat]


def notes_of(staff: ET.Element) -> list[tuple[int, int]]:
    return [(int(n.findtext("pitch")), int(n.findtext("tpc2")))
            for n in staff.iter("Note")]


ALTO = Doubling("Alto", "A.", "alto-saxophone", (Source("Oboe 1"),))


# ---------------------------------------------------------------- the interval
def test_the_written_interval_is_counted_in_fifths() -> None:
    assert fifths_for(-1, -2) == 2       # B flat: written a major second up
    assert fifths_for(-5, -9) == 3       # E flat: written a major sixth up
    assert fifths_for(-8, -14) == 2      # B flat tenor, a ninth down
    assert fifths_for(-12, -21) == 3     # E flat baritone, a thirteenth down
    assert fifths_for(-4, -7) == 1       # horn in F
    assert fifths_for(0, 0) == 0


def test_an_octave_transposition_does_not_change_the_spelling() -> None:
    assert fifths_for(-7, -12) == 0      # double bass
    assert fifths_for(7, 12) == 0        # piccolo


def test_every_catalog_saxophone_agrees_with_its_own_transposition() -> None:
    """The fifths and the semitones have to describe the same interval."""
    for key in ("soprano-saxophone", "alto-saxophone",
                "tenor-saxophone", "baritone-saxophone"):
        profile = get_instrument_profile(key)
        shift = fifths_for(profile.transpose.diatonic, profile.transpose.chromatic)
        written = -profile.transpose.chromatic % 12
        assert pitch_class(14 + shift) == written % 12, key


# ------------------------------------------------------------------- one bar
def test_the_sounding_pitch_is_kept_and_the_spelling_moves() -> None:
    bar = ET.fromstring(measure(chord((58,), (12,))))    # concert B flat
    retune(bar, octaves=0, fifths=2, clef="G")
    note = bar.find(".//Note")
    assert note.findtext("pitch") == "58"
    assert note.findtext("tpc") == "12"
    assert note.findtext("tpc2") == "14"                 # written C


def test_an_octave_moves_the_sounding_pitch() -> None:
    bar = ET.fromstring(measure(chord((38,), (16,))))
    retune(bar, octaves=1, fifths=3, clef="G")
    assert bar.find(".//pitch").text == "50"


def test_the_explicit_accidentals_are_dropped() -> None:
    bar = ET.fromstring(measure(chord(
        (58,), (12,), extra="<Accidental><subtype>accidentalFlat</subtype></Accidental>")))
    retune(bar, octaves=0, fifths=2, clef="G")
    assert bar.findall(".//Accidental") == []


def test_the_clef_becomes_the_one_the_new_instrument_reads() -> None:
    bar = ET.fromstring(measure(
        "<Clef><concertClefType>F</concertClefType>"
        "<transposingClefType>F</transposingClefType></Clef>" + chord((38,))))
    retune(bar, octaves=0, fifths=3, clef="G")
    clef = bar.find(".//Clef")
    assert clef.findtext("concertClefType") == "G"
    assert clef.findtext("transposingClefType") == "G"


def test_the_key_signature_moves_by_the_same_fifths() -> None:
    bar = ET.fromstring(measure(
        "<KeySig><concertKey>-1</concertKey><mode>minor</mode></KeySig>" + chord((58,))))
    retune(bar, octaves=0, fifths=3, clef="G")
    key = bar.find(".//KeySig")
    assert key.findtext("concertKey") == "-1"
    assert key.findtext("actualKey") == "2"
    # and it sits where MuseScore writes it, right after the concert key
    assert [child.tag for child in key] == ["concertKey", "actualKey", "mode"]


def test_a_concert_instrument_carries_no_written_key() -> None:
    bar = ET.fromstring(measure(
        "<KeySig><concertKey>2</concertKey><actualKey>4</actualKey></KeySig>" + chord((58,))))
    retune(bar, octaves=0, fifths=0, clef="F")
    assert bar.find(".//KeySig").find("actualKey") is None


# ------------------------------------------------------------- the whole staff
def test_a_doubling_adds_one_staff_after_the_one_named() -> None:
    tree = score({"Oboe 1": [measure(chord((70,)))],
                  "Fagotto 1": [measure(chord((50,)))]})
    reports = add_doublings(tree, [ALTO], after="Oboe 1")
    root = tree.getroot().find("Score")
    assert [p.findtext("trackName") for p in root.findall("Part")] == [
        "Oboe 1", "Alto", "Fagotto 1"]
    assert [s.get("id") for s in root.findall("Staff")] == ["1", "2", "3"]
    assert reports[0].staff == "2"


def test_the_doubling_plays_the_line_it_was_given() -> None:
    tree = score({"Oboe 1": [measure(chord((70,), (17,)))],
                  "Fagotto 1": [measure(rest())]})
    add_doublings(tree, [ALTO], after="Oboe 1")
    assert notes_of(staff_named(tree, "Alto")) == [(70, 20)]   # A -> F sharp


def test_a_source_can_be_moved_by_an_octave() -> None:
    tree = score({"Fagotto 1": [measure(chord((38,), (16,)))],
                  "Oboe 1": [measure(rest())]})
    doubling = Doubling("Alto", "A.", "alto-saxophone", (Source("Fagotto 1", octaves=1),))
    add_doublings(tree, [doubling], after="Fagotto 1")
    assert notes_of(staff_named(tree, "Alto")) == [(50, 19)]


def test_the_first_source_that_plays_provides_the_bar() -> None:
    """A line written across a shared desk comes back together on one staff."""
    tree = score({
        "Trombone 3": [measure(chord((50,), (16,))), measure(rest()), measure(chord((52,), (18,)))],
        "Tuba": [measure(chord((33,))), measure(chord((35,), (12,))), measure(chord((30,)))],
    })
    doubling = Doubling("Baritono", "B.", "baritone-saxophone",
                        (Source("Trombone 3"), Source("Tuba", octaves=1)))
    reports = add_doublings(tree, [doubling], after="Tuba")
    assert [p for p, _t in notes_of(staff_named(tree, "Baritono"))] == [50, 47, 52]
    assert reports[0].bars_from == {"Trombone 3": [1, 3], "Tuba": [2]}


def test_a_bar_nobody_plays_is_a_rest() -> None:
    tree = score({"Oboe 1": [measure(rest()), measure(chord((70,)))],
                  "Fagotto 1": [measure(rest()), measure(rest())]})
    add_doublings(tree, [ALTO], after="Oboe 1")
    first = staff_named(tree, "Alto").findall("Measure")[0]
    assert first.find(".//Chord") is None
    assert first.find(".//Rest") is not None


def test_several_doublings_go_in_as_a_block() -> None:
    tree = score({"Oboe 1": [measure(chord((70,)))],
                  "Fagotto 1": [measure(chord((50,)))]})
    pair = [Doubling("Alto", "A.", "alto-saxophone", (Source("Oboe 1"),)),
            Doubling("Tenore", "T.", "tenor-saxophone", (Source("Fagotto 1"),))]
    add_doublings(tree, pair, after="Oboe 1")
    root = tree.getroot().find("Score")
    assert [p.findtext("trackName") for p in root.findall("Part")] == [
        "Oboe 1", "Alto", "Tenore", "Fagotto 1"]
    assert [s.get("id") for s in root.findall("Staff")] == ["1", "2", "3", "4"]
    # the second doubling still read the source it was given, not the one that
    # moved into that seat
    assert [p for p, _t in notes_of(staff_named(tree, "Tenore"))] == [50]


# ------------------------------------------------------------------ the report
def test_the_report_counts_what_falls_outside_the_range() -> None:
    tree = score({"Fagotto 1": [measure(chord((38,)))],   # D2, under an alto sax
                  "Oboe 1": [measure(rest())]})
    doubling = Doubling("Alto", "A.", "alto-saxophone", (Source("Fagotto 1"),))
    report = add_doublings(tree, [doubling], after="Fagotto 1")[0]
    assert not report.fits()
    assert report.below_range == 1
    assert any("outside" in line for line in report.notes)


def test_a_line_that_fits_is_reported_as_fitting() -> None:
    tree = score({"Fagotto 1": [measure(chord((50,)))],
                  "Oboe 1": [measure(rest())]})
    doubling = Doubling("Alto", "A.", "alto-saxophone", (Source("Fagotto 1"),))
    report = add_doublings(tree, [doubling], after="Fagotto 1")[0]
    assert report.fits()
    assert (report.lowest, report.highest) == (50, 50)
    assert report.notes_written == 1


# ------------------------------------------------------------------ the part
def test_the_new_part_carries_the_instrument_in_full() -> None:
    tree = score({"Oboe 1": [measure(chord((70,)))], "Fagotto 1": [measure(rest())]})
    add_doublings(tree, [ALTO], after="Oboe 1")
    root = tree.getroot().find("Score")
    instrument = root.findall("Part")[1].find("Instrument")
    assert instrument.get("id") == "alto-saxophone"
    assert instrument.findtext("instrumentId") == "wind.reed.saxophone.alto"
    assert instrument.findtext("clef") == "G"
    assert instrument.findtext("transposeChromatic") == "-9"
    # sounding, because MuseScore compares these against Note.pitch
    assert instrument.findtext("minPitchP") == "49"
    assert instrument.findtext("maxPitchP") == "92"


def test_the_new_part_takes_a_free_id_and_channel() -> None:
    tree = score({"Oboe 1": [measure(chord((70,)))], "Fagotto 1": [measure(rest())]})
    add_doublings(tree, [ALTO], after="Oboe 1")
    parts = tree.getroot().find("Score").findall("Part")
    ids = [p.get("id") for p in parts]
    assert len(set(ids)) == len(ids)
    seats = [(c.findtext("midiPort"), c.findtext("midiChannel"))
             for p in parts for c in p.find("Instrument").findall("Channel")]
    assert len(set(seats)) == len(seats)


def test_a_bracket_reaching_across_the_new_staff_is_widened() -> None:
    tree = score({"Oboe 1": [measure(chord((70,)))],
                  "Fagotto 1": [measure(rest())]}, bracket_span=2)
    add_doublings(tree, [ALTO], after="Oboe 1")
    first = tree.getroot().find("Score").findall("Part")[0]
    assert first.find("Staff").find("bracket").get("span") == "3"


# ----------------------------------------------------------------- resolution
def test_a_staff_can_be_named_or_numbered() -> None:
    tree = score({"Oboe 1": [measure(rest())], "Fagotto 1": [measure(rest())]})
    root = tree.getroot().find("Score")
    assert find_staff(root, "2") == "2"
    assert find_staff(root, "Fagotto 1") == "2"
    assert find_staff(root, "fagotto") == "2"


def test_an_unknown_staff_says_what_the_score_has() -> None:
    tree = score({"Oboe 1": [measure(rest())]})
    with pytest.raises(DoublingError, match="Oboe 1"):
        find_staff(tree.getroot().find("Score"), "Tuba")


def test_an_ambiguous_name_is_refused() -> None:
    tree = score({"Oboe 1": [measure(rest())], "Oboe 2": [measure(rest())]})
    with pytest.raises(DoublingError, match="more than one"):
        find_staff(tree.getroot().find("Score"), "oboe")


def test_a_source_of_the_wrong_length_is_refused() -> None:
    tree = score({"Oboe 1": [measure(rest()), measure(rest())],
                  "Fagotto 1": [measure(rest())]})
    # the shorter staff is the one the doubling reads
    doubling = Doubling("Alto", "A.", "alto-saxophone", (Source("Fagotto 1"),))
    with pytest.raises(DoublingError, match="bars"):
        add_doublings(tree, [doubling], after="Oboe 1")


# ------------------------------------------------------------------- the file
def test_doubling_a_file_writes_an_archive_and_seeds_the_mixer(tmp_path: Path) -> None:
    tree = score({"Oboe 1": [measure(chord((70,)))], "Fagotto 1": [measure(rest())]})
    source = tmp_path / "score.mscz"
    with zipfile.ZipFile(source, "w") as out:
        out.writestr("score.mscx", ET.tostring(tree.getroot(), encoding="unicode"))
        out.writestr("audiosettings.json",
                     json.dumps({"tracks": [{"partId": "1", "instrumentId": "oboe"}]}))
    target = tmp_path / "out.mscz"
    reports = add_doubling_file(source, target, doublings=[ALTO], after="Oboe 1")
    assert reports[0].staff == "2"
    with zipfile.ZipFile(target) as archive:
        mixer = json.loads(archive.read("audiosettings.json"))
        body = ET.fromstring(archive.read("score.mscx"))
    assert [t["partId"] for t in mixer["tracks"]] == ["1", "3"]
    assert [t.get("instrumentId") for t in mixer["tracks"]][1] == "alto-saxophone"
    assert len(body.find("Score").findall("Staff")) == 3


# -------------------------------------------------------------- the invariant
def test_every_written_spelling_matches_the_written_pitch() -> None:
    """tpc2 and pitch have to describe the same note, or MuseScore draws nonsense."""
    spelled = ((60, 14), (61, 21), (58, 12), (66, 20), (63, 11), (68, 22))
    for key in ("soprano-saxophone", "alto-saxophone",
                "tenor-saxophone", "baritone-saxophone"):
        profile = get_instrument_profile(key)
        shift = fifths_for(profile.transpose.diatonic, profile.transpose.chromatic)
        bar = ET.fromstring(measure(*[chord((p,), (t,)) for p, t in spelled]))
        retune(bar, octaves=0, fifths=shift, clef="G")
        for note in bar.iter("Note"):
            written = int(note.findtext("pitch")) - profile.transpose.chromatic
            assert written % 12 == pitch_class(int(note.findtext("tpc2"))), key


def test_a_line_taken_from_the_top_staff_leaves_the_score_s_marks_there() -> None:
    """The top staff holds what the whole score has: the new staff plays its notes
    and prints none of it again."""
    top = ("<Measure><eid>M1</eid><startRepeat/><voice>"
           "<RehearsalMark><eid>RM</eid><text>A</text></RehearsalMark>"
           "<Tempo><tempo>2</tempo><text>Allegro</text></Tempo>"
           '<Spanner type="Volta"><Volta><endings>1</endings></Volta><next><location>'
           "<fractions>1/1</fractions></location></next></Spanner>"
           + chord((70,), duration="whole") +
           "</voice><LayoutBreak><subtype>line</subtype></LayoutBreak>"
           "<vspacerDown>3</vspacerDown></Measure>")
    tree = score({"Oboe 1": [top], "Fagotto 1": [measure(chord((50,), duration="whole"))]})
    add_doublings(tree, [ALTO], after="Oboe 1")
    new = staff_named(tree, "Alto").find("Measure")
    assert [c.tag for c in new] == ["voice", "vspacerDown"]
    assert [c.tag for c in new.find("voice")] == ["Chord"]
    original = staff_named(tree, "Oboe 1").find("Measure")
    assert original.findtext("eid") == "M1" and original.find("voice/RehearsalMark") is not None


def test_the_staves_that_repeat_the_system_marks_follow_their_staff() -> None:
    tree = score({"Oboe 1": [measure(chord((70,)))], "Fagotto 1": [measure(chord((50,)))]})
    body = tree.getroot().find("Score")
    body.insert(1, ET.fromstring('<SystemObjects><Instance staffId="2"/></SystemObjects>'))
    add_doublings(tree, [ALTO], after="Oboe 1")
    assert body.find("SystemObjects/Instance").get("staffId") == "3"


def test_an_instrument_not_in_the_catalog_is_a_doubling_error() -> None:
    tree = score({"Oboe 1": [measure(chord((70,)))]})
    wrong = Doubling("Sax", "S.", "no-such-sax", (Source("Oboe 1"),))
    with pytest.raises(DoublingError, match="no-such-sax"):
        add_doublings(tree, [wrong], after="Oboe 1")
    assert issubclass(DoublingError, ValueError)


def test_a_file_that_is_not_a_mscz_is_a_doubling_error(tmp_path: Path) -> None:
    source = tmp_path / "broken.mscz"
    source.write_text("not a zip")
    with pytest.raises(DoublingError, match="not a readable MuseScore file"):
        add_doubling_file(source, tmp_path / "out.mscz", doublings=[ALTO], after="Oboe 1")


def test_a_collapsed_rest_is_not_a_bar_of_the_doubling() -> None:
    """A file showing multi-bar rests writes each as a <Measure> more; the doubling
    counts the real bars, and MuseScore builds the rests again."""
    collapsed = ('<Measure len="2/1"><multiMeasureRest>2</multiMeasureRest><voice>'
                 + rest() + "</voice></Measure>")
    tree = score({"Oboe 1": [measure(rest()), collapsed, measure(rest()),
                             measure(chord((70,)))],
                  "Fagotto 1": [measure(rest()), collapsed, measure(rest()),
                                measure(rest())]})
    reports = add_doublings(tree, [ALTO], after="Oboe 1")
    assert reports[0].bars_from == {"Oboe 1": [3]}
    root = tree.getroot().find("Score")
    assert all(len(staff.findall("Measure")) == 3 for staff in root.findall("Staff"))
