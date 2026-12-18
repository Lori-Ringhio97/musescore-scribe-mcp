"""Checks and edits on an existing MuseScore file, on generated files only."""

from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.score import file_tools
from src.score.mscore_file import (
    ScoreFile,
    ScoreFileError,
    format_version,
    in_current_format,
)

TPC = ["Fbb", "Cbb", "Gbb", "Dbb", "Abb", "Ebb", "Bbb", "Fb", "Cb", "Gb", "Db", "Ab", "Eb",
       "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#", "E#", "B#"]
SEMI = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
ALTER = {"bb": -2, "b": -1, "": 0, "#": 1, "##": 2}

#: name, abbreviation, chromatic, diatonic, fifths written minus sounding
F_TRUMPET = ("Tromba in F", "Tr. F", 5, 3, 1)
BB_TRUMPET = ("Tromba in si♭", "Tr. si♭", -2, -1, 2)
C_TRUMPET = ("Tromba in C", "Tr. C", 0, 0, 0)


def note_xml(written: str, instrument: tuple, *, eid: str, accidental: str | None = None,
             tie: str | None = None) -> str:
    letter, rest = written[0], written[1:]
    acc = rest.rstrip("0123456789")
    octave = int(rest[len(acc):])
    alter = ALTER[acc]
    written_midi = 12 * (octave + 1) + SEMI[letter] + alter
    tpc2 = TPC.index(letter + acc) - 1
    tpc = tpc2 - instrument[4]
    sign = (f"<Accidental><role>1</role><subtype>{accidental}</subtype></Accidental>"
            if accidental else "")
    tied = ""
    if tie == "out":
        tied = ('<Spanner type="Tie"><Tie/><next><location><measures>1</measures>'
                "</location></next></Spanner>")
    elif tie == "in":
        tied = ('<Spanner type="Tie"><prev><location><measures>-1</measures>'
                "</location></prev></Spanner>")
    return (f"<Note><eid>{eid}</eid>{sign}{tied}<pitch>{written_midi + instrument[2]}</pitch>"
            f"<tpc>{tpc}</tpc><tpc2>{tpc2}</tpc2></Note>")


def bar_xml(contents: list[str], *, head: str = "", extra: str = "", measure: str = "") -> str:
    """A 2/4 bar: each item a half note (a written name) or "rest"."""
    body = []
    for item in contents:
        if item == "rest":
            body.append("<Rest><durationType>half</durationType></Rest>")
        else:
            body.append(item)
    return f"<Measure>{measure}<voice>{head}{extra}{''.join(body)}</voice></Measure>"


def chord(note: str) -> str:
    return f"<Chord><durationType>half</durationType>{note}</Chord>"


def part_xml(part_id: str, instrument: tuple) -> str:
    name, abbreviation, chromatic, diatonic, _ = instrument
    return (f'<Part id="{part_id}"><Staff><StaffType group="pitched"/></Staff>'
            f"<trackName>{name}</trackName><Instrument><longName>{name}</longName>"
            f"<shortName>{abbreviation}</shortName>"
            f"<transposeDiatonic>{diatonic}</transposeDiatonic>"
            f"<transposeChromatic>{chromatic}</transposeChromatic></Instrument></Part>")


def score_xml(parts: list[tuple[str, tuple]], staves: list[list[str]], *,
              initial_part: str | None = None, vbox: bool = True) -> str:
    head = "<TimeSig><sigN>2</sigN><sigD>4</sigD></TimeSig>"
    staff_xml = []
    for number, bars in enumerate(staves, start=1):
        box = "<VBox><Text><style>title</style><text>Prova</text></Text></VBox>" \
            if (vbox and number == 1) else ""
        rendered = [bars[0].replace("<voice>", f"<voice>{head}", 1), *bars[1:]]
        staff_xml.append(f'<Staff id="{number}">{box}{"".join(rendered)}</Staff>')
    initial = f"<initialPartId>{initial_part}</initialPartId>" if initial_part else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
            f"{initial}<Division>480</Division>"
            + "".join(part_xml(pid, inst) for pid, inst in parts)
            + "".join(staff_xml) + "</Score></museScore>")


def write_mscz(path: Path, main: str, parts: dict[str, str] | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Prova.mscx", main)
        for name, text in (parts or {}).items():
            archive.writestr(f"Excerpts/{name}/{name}.mscx", text)
    return path


def read_back(path: Path, member: str = "Prova.mscx") -> ET.Element:
    with zipfile.ZipFile(path) as archive:
        return ET.fromstring(archive.read(member))


def two_transpositions(tmp_path: Path, *, second_bar_b: str = "C5") -> Path:
    """The same two bars for a trumpet in F and in B flat."""
    f_bars = [bar_xml([chord(note_xml("G4", F_TRUMPET, eid="f1"))]),
              bar_xml([chord(note_xml("F4", F_TRUMPET, eid="f2"))])]
    b_bars = [bar_xml([chord(note_xml("D5", BB_TRUMPET, eid="b1"))]),
              bar_xml([chord(note_xml(second_bar_b, BB_TRUMPET, eid="b2"))])]
    return write_mscz(tmp_path / "t.mscz",
                      score_xml([("1", F_TRUMPET), ("2", BB_TRUMPET)], [f_bars, b_bars]))


# -- reading ----------------------------------------------------------------------
def test_staves_are_found_by_number_and_by_name(tmp_path: Path) -> None:
    with ScoreFile.open(two_transpositions(tmp_path)) as sf:
        assert sf.staff("2").name == "Tromba in si♭"
        assert sf.staff("tromba in f").staff == 1
        assert sf.staff("Tr. si♭").chromatic == -2
        with pytest.raises(ScoreFileError):
            sf.staff("Corno")


def test_notes_carry_their_written_and_sounding_names(tmp_path: Path) -> None:
    with ScoreFile.open(two_transpositions(tmp_path)) as sf:
        info = sf.staff("1")
        first = next(sf.notes(sf.staff_element(1)))
        assert first.written(info.chromatic) == "G4"
        assert first.sounding == "C5"


def test_collapsed_measures_are_not_bars(tmp_path: Path) -> None:
    collapsed = '<Measure len="4/4"><multiMeasureRest>2</multiMeasureRest><voice>' \
                "<Rest><durationType>measure</durationType></Rest></voice></Measure>"
    bars = [bar_xml(["rest"]), collapsed, bar_xml(["rest"]), bar_xml([chord(
        note_xml("C5", C_TRUMPET, eid="c1"))])]
    path = write_mscz(tmp_path / "c.mscz", score_xml([("1", C_TRUMPET)], [bars]))
    with ScoreFile.open(path) as sf:
        assert len(sf.bars(sf.staff_element(1))) == 3


# -- transpositions -----------------------------------------------------------------
def test_one_part_in_two_transpositions_has_no_differences(tmp_path: Path) -> None:
    with ScoreFile.open(two_transpositions(tmp_path)) as sf:
        assert file_tools.compare_transpositions(sf, sf.staff("1"), sf.staff("2")) == []


def test_a_different_sounding_note_is_reported(tmp_path: Path) -> None:
    with ScoreFile.open(two_transpositions(tmp_path, second_bar_b="D5")) as sf:
        found = file_tools.compare_transpositions(sf, sf.staff("1"), sf.staff("2"))
    assert [(f.bar, f.kind) for f in found] == [(2, "sound")]


def test_a_note_spelled_against_its_transposition_is_reported(tmp_path: Path) -> None:
    """B# sounds like C but is not how a B flat trumpet writes that note."""
    with ScoreFile.open(two_transpositions(tmp_path, second_bar_b="B#4")) as sf:
        found = file_tools.compare_transpositions(sf, sf.staff("1"), sf.staff("2"))
    assert [(f.bar, f.kind) for f in found] == [(2, "spelling")]


# -- courtesy accidentals -------------------------------------------------------------
def sharp_then_natural(tmp_path: Path, **second) -> Path:
    bars = [bar_xml([chord(note_xml("F#4", F_TRUMPET, eid="n1",
                                    tie="out" if second.get("tie") else None))]),
            bar_xml([chord(note_xml("F#4" if second.get("tie") else "F4", F_TRUMPET, eid="n2",
                                    accidental=second.get("accidental"),
                                    tie="in" if second.get("tie") else None))])]
    return write_mscz(tmp_path / "s.mscz", score_xml([("1", F_TRUMPET)], [bars]))


def test_a_natural_after_a_sharp_with_no_sign_is_found(tmp_path: Path) -> None:
    with ScoreFile.open(sharp_then_natural(tmp_path)) as sf:
        assert [n.bar for n in file_tools.cancellations(sf, sf.staff("1"))] == [2]


def test_a_printed_natural_is_not(tmp_path: Path) -> None:
    path = sharp_then_natural(tmp_path, accidental="accidentalNatural")
    with ScoreFile.open(path) as sf:
        assert file_tools.cancellations(sf, sf.staff("1")) == []


def test_a_tied_note_is_not(tmp_path: Path) -> None:
    with ScoreFile.open(sharp_then_natural(tmp_path, tie=True)) as sf:
        assert file_tools.cancellations(sf, sf.staff("1")) == []


def test_the_key_signature_says_what_cancelling_means(tmp_path: Path) -> None:
    """Under one flat, B natural to B flat prints nothing - that is the gap."""
    key = "<KeySig><concertKey>-1</concertKey></KeySig>"
    bars = [bar_xml([chord(note_xml("B4", C_TRUMPET, eid="k1",
                                    accidental="accidentalNatural"))], head=key),
            bar_xml([chord(note_xml("Bb4", C_TRUMPET, eid="k2"))])]
    path = write_mscz(tmp_path / "k.mscz", score_xml([("1", C_TRUMPET)], [bars]))
    with ScoreFile.open(path) as sf:
        assert [n.bar for n in file_tools.cancellations(sf, sf.staff("1"))] == [2]


def test_courtesy_signs_are_printed_in_the_score_and_its_part(tmp_path: Path) -> None:
    bars = [bar_xml([chord(note_xml("F#4", F_TRUMPET, eid="n1"))]),
            bar_xml([chord(note_xml("F4", F_TRUMPET, eid="n2"))])]
    main = score_xml([("1", F_TRUMPET)], [bars])
    part = score_xml([("1", F_TRUMPET)], [bars], initial_part="1")
    source = write_mscz(tmp_path / "p.mscz", main, {"0_Tromba": part})
    target = tmp_path / "out.mscz"
    report = file_tools.add_courtesy_accidentals(source, target)
    assert [(c["bar"], c["note"], c["in_part"]) for c in report.changes] == [(2, "F4", True)]
    for member in ("Prova.mscx", "Excerpts/0_Tromba/0_Tromba.mscx"):
        notes = list(read_back(target, member).iter("Note"))
        sign = notes[1].find("Accidental")
        assert sign is not None and sign.findtext("subtype") == "accidentalNatural"
        assert sign.findtext("role") == "1"


# -- part names -----------------------------------------------------------------------
def test_a_part_is_renamed_in_the_score_and_in_its_extracted_part(tmp_path: Path) -> None:
    bars = [bar_xml([chord(note_xml("C5", C_TRUMPET, eid="c1"))])]
    part = score_xml([("1", C_TRUMPET)], [bars], initial_part="1").replace(
        "<Division>", "<name>Tromba in C</name><Division>").replace(
        "<Part ", '<metaTag name="partName">Tromba in C</metaTag><Part ', 1).replace(
        "<text>Prova</text>", "<text>Prova</text></Text><Text><style>instrument_excerpt"
        "</style><text>Tromba in C</text>")
    duo = score_xml([("1", C_TRUMPET), ("2", F_TRUMPET)], [bars, bars])
    source = write_mscz(tmp_path / "n.mscz", duo, {"0_Tromba": part, "1_Tutte": duo})
    target = tmp_path / "out.mscz"
    report = file_tools.rename_part(source, target, "Tromba in C", "Tromba in do", "Tr. do")
    assert {"in": "score", "from": ["Tromba in C", "Tr. C"],
            "to": ["Tromba in do", "Tr. do"]} in report.changes
    for member in ("Prova.mscx", "Excerpts/0_Tromba/0_Tromba.mscx",
                   "Excerpts/1_Tutte/1_Tutte.mscx"):
        first = read_back(target, member).find("Score/Part")
        assert first is not None
        assert first.findtext("trackName") == "Tromba in do"
        assert first.findtext("Instrument/longName") == "Tromba in do"
        assert first.findtext("Instrument/shortName") == "Tr. do"
    alone = read_back(target, "Excerpts/0_Tromba/0_Tromba.mscx").find("Score")
    assert alone is not None and alone.findtext("name") == "Tromba in do"
    assert alone.find("metaTag").text == "Tromba in do"  # type: ignore[union-attr]
    frame = [t.findtext("text") for t in alone.iter("Text")
             if t.findtext("style") == "instrument_excerpt"]
    assert frame == ["Tromba in do"]
    both = read_back(target, "Excerpts/1_Tutte/1_Tutte.mscx")
    assert both.findtext("Score/name") is None
    assert [p.findtext("Instrument/longName") for p in both.iter("Part")] == [
        "Tromba in do", "Tromba in F"]


def test_a_part_needs_a_name(tmp_path: Path) -> None:
    bars = [bar_xml([chord(note_xml("C5", C_TRUMPET, eid="c1"))])]
    source = write_mscz(tmp_path / "n.mscz", score_xml([("1", C_TRUMPET)], [bars]))
    with pytest.raises(ScoreFileError):
        file_tools.rename_part(source, tmp_path / "out.mscz", "1", "  ")


# -- rehearsal letters ----------------------------------------------------------------
def test_a_part_without_letters_is_given_the_scores(tmp_path: Path) -> None:
    letter = "<RehearsalMark><eid>rA</eid><text>A</text></RehearsalMark>"
    main_bars = [bar_xml([chord(note_xml("C5", C_TRUMPET, eid="c1"))]),
                 bar_xml([chord(note_xml("D5", C_TRUMPET, eid="c2"))], extra=letter)]
    part_bars = [bar_xml([chord(note_xml("C5", C_TRUMPET, eid="p1"))]),
                 bar_xml([chord(note_xml("D5", C_TRUMPET, eid="p2"))])]
    source = write_mscz(tmp_path / "l.mscz", score_xml([("1", C_TRUMPET)], [main_bars]),
                        {"0_Tromba": score_xml([("1", C_TRUMPET)], [part_bars],
                                               initial_part="1")})
    target = tmp_path / "out.mscz"
    report = file_tools.give_parts_rehearsal_marks(source, target)
    assert report.changes == [{"part": "0_Tromba", "added": ["A"]}]
    part = read_back(target, "Excerpts/0_Tromba/0_Tromba.mscx")
    marks = list(part.iter("RehearsalMark"))
    assert [m.findtext("linkedTo") for m in marks] == ["rA"]


def test_a_bar_line_kept_in_a_collapsed_rest_moves_to_the_rests_last_bar(tmp_path: Path) -> None:
    """MuseScore keeps a double bar set on a long rest inside the rest's display."""
    collapsed = ('<Measure len="6/4"><multiMeasureRest>3</multiMeasureRest><voice>'
                 "<Rest><durationType>measure</durationType></Rest>"
                 "<BarLine><eid>bl</eid><subtype>double</subtype></BarLine></voice></Measure>")
    bars = [bar_xml([chord(note_xml("C5", C_TRUMPET, eid="c1"))]),
            bar_xml(["rest"]), collapsed, bar_xml(["rest"]), bar_xml(["rest"]),
            bar_xml([chord(note_xml("D5", C_TRUMPET, eid="c2"))])]
    path = write_mscz(tmp_path / "b.mscz", score_xml([("1", C_TRUMPET)], [bars]))
    with ScoreFile.open(path) as sf:
        ScoreFile.drop_collapsed(sf.main)
        real = sf.bars(sf.staff_element(1))
        assert len(real) == 5
        assert [i for i, m in enumerate(real, 1) if m.find(".//BarLine") is not None] == [4]


# -- adding parts -----------------------------------------------------------------------
def existing_score(tmp_path: Path) -> Path:
    letter = "<RehearsalMark><eid>rA</eid><text>A</text></RehearsalMark>"
    bars = [bar_xml([chord(note_xml("C5", BB_TRUMPET, eid="x1"))], measure="<eid>m1</eid>"),
            bar_xml([chord(note_xml("D5", BB_TRUMPET, eid="x2"))], extra=letter,
                    measure="<eid>m2</eid><startRepeat/>")]
    return write_mscz(tmp_path / "score.mscz",
                      score_xml([("1", BB_TRUMPET)], [bars]),
                      {"0_Tromba": score_xml([("1", BB_TRUMPET)], [bars], initial_part="1")})


def new_staves(tmp_path: Path, bars: int = 2) -> Path:
    staff = [bar_xml([chord(note_xml("G4", F_TRUMPET, eid=f"n{i}"))],
                     measure=f"<eid>new{i}</eid>") for i in range(bars)]
    path = tmp_path / "new.mscx"
    path.write_text(score_xml([("1", F_TRUMPET)], [staff], vbox=True), encoding="utf-8")
    return path


def test_new_staves_go_first_and_take_the_scores_own_marks(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = file_tools.add_parts(existing_score(tmp_path), new_staves(tmp_path), target)
    assert report.changes[0]["added"] == ["Tromba in F"]
    score = read_back(target).find("Score")
    parts = score.findall("Part")
    assert [p.findtext("Instrument/longName") for p in parts] == ["Tromba in F", "Tromba in si♭"]
    assert [p.get("id") for p in parts] == ["2", "1"]        # the old part keeps its id
    staves = score.findall("Staff")
    assert [s.get("id") for s in staves] == ["1", "2"]
    first = staves[0]
    assert first.find("VBox").findtext("Text/text") == "Prova"
    assert staves[1].find("VBox") is None
    # the letter and the repeat moved with their ids; the new staff's own ids are gone
    assert [m.findtext("eid") for m in first.iter("RehearsalMark")] == ["rA"]
    assert first.find("Measure[2]/startRepeat") is not None
    assert [m.findtext("eid") for m in first.findall("Measure")] == ["m1", "m2"]
    assert staves[1].find(".//RehearsalMark") is None


def test_a_tempo_change_moves_to_the_new_first_staff(tmp_path: Path) -> None:
    """MuseScore copies a "rit." line into every part, as it does a tempo mark:
    it is the score's, and stays on the top staff."""
    rit = ('<Spanner type="GradualTempoChange"><GradualTempoChange><beginText>rit.</beginText>'
           "</GradualTempoChange><next><location><measures>1</measures></location></next>"
           "</Spanner>")
    end = ('<Spanner type="GradualTempoChange"><prev><location><measures>-1</measures>'
           "</location></prev></Spanner>")
    bars = [bar_xml([chord(note_xml("C5", BB_TRUMPET, eid="x1"))], head=rit),
            bar_xml([chord(note_xml("D5", BB_TRUMPET, eid="x2"))], head=end)]
    source = write_mscz(tmp_path / "score.mscz", score_xml([("1", BB_TRUMPET)], [bars]))
    target = tmp_path / "out.mscz"
    file_tools.add_parts(source, new_staves(tmp_path), target, position="first")
    first, old = read_back(target).find("Score").findall("Staff")
    lines = [[s.find("GradualTempoChange") is not None
              for s in bar.iter("Spanner") if s.get("type") == "GradualTempoChange"]
             for bar in first.findall("Measure")]
    assert lines == [[True], [False]]
    assert first.find(".//GradualTempoChange/beginText").text == "rit."
    assert not [s for s in old.iter("Spanner") if s.get("type") == "GradualTempoChange"]


def test_new_staves_can_go_after_a_named_part(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    file_tools.add_parts(existing_score(tmp_path), new_staves(tmp_path), target,
                         position="after:Tromba in si♭")
    score = read_back(target).find("Score")
    assert [p.findtext("Instrument/longName") for p in score.findall("Part")] == \
        ["Tromba in si♭", "Tromba in F"]
    first = score.find("Staff")
    assert [m.findtext("eid") for m in first.iter("RehearsalMark")] == ["rA"]
    assert score.findall("Staff")[1].find(".//RehearsalMark") is None


@pytest.mark.parametrize(("position", "span", "joined"), [
    ("after:Tromba in C", "3", ["1", "1", None]),
    ("before:Tromba in C", "3", ["1", "1", None]),
    ("before:Tromba in si♭", "2", [None, "1", None])])
def test_a_new_part_joins_the_bracket_it_is_placed_in(tmp_path: Path, position: str, span: str,
                                                      joined: list) -> None:
    bars = [bar_xml([chord(note_xml("C5", BB_TRUMPET, eid=f"x{i}"))]) for i in range(2)]
    main = score_xml([("1", BB_TRUMPET), ("2", C_TRUMPET)], [bars, bars])
    root = ET.fromstring(main)
    top = root.find("Score/Part/Staff")
    ET.SubElement(top, "bracket", {"type": "0", "span": "2", "col": "0"})
    ET.SubElement(top, "barLineSpan").text = "1"
    source = write_mscz(tmp_path / "s.mscz", ET.tostring(root, encoding="unicode"))
    file_tools.add_parts(source, new_staves(tmp_path), tmp_path / "out.mscz", position=position)
    staves = [p.find("Staff") for p in read_back(tmp_path / "out.mscz").findall("Score/Part")]
    assert [b.get("span") for s in staves for b in s.findall("bracket")] == [span]
    assert [s.findtext("barLineSpan") for s in staves] == joined


def test_an_old_file_is_brought_to_the_current_format_first(tmp_path: Path) -> None:
    """A MuseScore 3 file reads a new staff by its own rules and loses its key."""
    old = existing_score(tmp_path)
    with zipfile.ZipFile(old) as bundle:
        names = {name: bundle.read(name) for name in bundle.namelist()}
    ancient = tmp_path / "ancient.mscz"
    with zipfile.ZipFile(ancient, "w") as bundle:
        for name, data in names.items():
            bundle.writestr(name, re.sub(rb'<museScore version="[\d.]+"',
                                         b'<museScore version="3.02"', data))
    assert format_version(ancient) == (3, 2)
    assert in_current_format(old, tmp_path, lambda *_: pytest.fail("not needed")) == (old, None)
    renewed, note = in_current_format(ancient, tmp_path,
                                      lambda source, target: shutil.copyfile(old, target))
    assert renewed != ancient and note is not None and "MuseScore 3" in note
    bare = write_mscz(tmp_path / "bare.mscz", score_xml([("1", BB_TRUMPET)], [[bar_xml([])]]))
    with pytest.raises(ScoreFileError, match="would lose staves"):
        in_current_format(ancient, tmp_path,
                          lambda source, target: shutil.copyfile(bare, target))


def test_a_system_object_staff_is_followed_to_its_new_number(tmp_path: Path) -> None:
    """MuseScore 4.4 names the staves that repeat the score's letters by number."""
    bars = [bar_xml([chord(note_xml("C5", BB_TRUMPET, eid=f"x{i}"))]) for i in range(2)]
    main = score_xml([("1", BB_TRUMPET), ("2", C_TRUMPET)], [bars, bars])
    main = main.replace("<Division>480</Division>", "<Division>480</Division><SystemObjects>"
                        '<Instance staffId="2"/></SystemObjects>')
    source = write_mscz(tmp_path / "s.mscz", main)
    target = tmp_path / "out.mscz"
    file_tools.add_parts(source, new_staves(tmp_path), target, position="first")
    score = read_back(target).find("Score")
    assert [s.get("id") for s in score.findall("Staff")] == ["1", "2", "3"]
    assert score.find("SystemObjects/Instance").get("staffId") == "3"


def key_change_score(tmp_path: Path, *, written_double: bool) -> Path:
    """Two bars, the second changing key, in a style that draws the double bar
    before a key change only where the change opens a system."""
    line = "<BarLine><subtype>double</subtype></BarLine>" if written_double else ""
    key = "<KeySig><concertKey>2</concertKey></KeySig>"
    bars = [bar_xml([chord(note_xml("C5", BB_TRUMPET, eid="x1"))], extra=line),
            bar_xml([chord(note_xml("D5", BB_TRUMPET, eid="x2"))], head=key)]
    main = score_xml([("1", BB_TRUMPET)], [bars]).replace(
        "<Division>480</Division>", "<Division>480</Division><Style>"
        "<keySigCourtesyBarlineMode>2</keySigCourtesyBarlineMode></Style>")
    return write_mscz(tmp_path / "score.mscz", main)


def test_a_double_bar_drawn_only_by_the_layout_is_named(tmp_path: Path) -> None:
    """Adding staves moves the system breaks, and with them the double bar the
    style draws before a key change that opens a system."""
    report = file_tools.add_parts(key_change_score(tmp_path, written_double=False),
                                  new_staves(tmp_path), tmp_path / "out.mscz")
    assert any("key change at bar 2 may come or go" in note for note in report.notes)


def test_a_double_bar_written_in_the_file_is_not(tmp_path: Path) -> None:
    report = file_tools.add_parts(key_change_score(tmp_path, written_double=True),
                                  new_staves(tmp_path), tmp_path / "out.mscz")
    assert not any("double bar" in note for note in report.notes)


def test_new_staves_with_a_different_number_of_bars_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ScoreFileError, match="bars"):
        file_tools.add_parts(existing_score(tmp_path), new_staves(tmp_path, bars=3),
                             tmp_path / "out.mscz")


def four_bars(tmp_path: Path, *, tie: bool = False) -> Path:
    names = ["C5", "D5", "E5", "F5"]
    bars = [bar_xml([chord(note_xml(name, BB_TRUMPET, eid=f"d{i}",
                                    tie=("out" if tie and i == 0 else
                                         "in" if tie and i == 1 else None)))])
            for i, name in enumerate(names)]
    return write_mscz(tmp_path / "four.mscz", score_xml([("1", BB_TRUMPET)], [bars]),
                      {"0_Tromba": score_xml([("1", BB_TRUMPET)], [bars], initial_part="1")})


def test_bars_taken_out_go_from_the_score_and_its_parts(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = file_tools.delete_bars(four_bars(tmp_path), target, 2, 3)
    assert report.changes[0]["count"] == 2
    for member in ("Prova.mscx", "Excerpts/0_Tromba/0_Tromba.mscx"):
        staff = read_back(target, member).find("Score/Staff")
        assert [m.findtext(".//eid") for m in staff.findall("Measure")] == ["d0", "d3"]


def test_a_tie_into_the_bars_taken_out_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ScoreFileError, match="runs from bar 1 to bar 2"):
        file_tools.delete_bars(four_bars(tmp_path, tie=True), tmp_path / "out.mscz", 2, 3)


def test_each_staff_can_lose_its_own_bars(tmp_path: Path) -> None:
    """A staff entered a bar out against the other: each moves up by its own bar."""
    def staff(prefix: str) -> list[str]:
        return [bar_xml([chord(note_xml(name, BB_TRUMPET, eid=f"{prefix}{i}"))])
                for i, name in enumerate(["C5", "D5", "E5", "F5"])]
    source = write_mscz(tmp_path / "two.mscz", score_xml(
        [("1", BB_TRUMPET), ("2", F_TRUMPET)], [staff("a"), staff("b")]))
    target = tmp_path / "out.mscz"
    file_tools.cut_bars(source, target, {1: [(2, 2)], 2: [(4, 4)]})
    first, second = read_back(target).find("Score").findall("Staff")
    assert [m.findtext(".//eid") for m in first.findall("Measure")] == ["a0", "a2", "a3"]
    assert [m.findtext(".//eid") for m in second.findall("Measure")] == ["b0", "b1", "b2"]
    with pytest.raises(ScoreFileError, match="as many bars"):
        file_tools.cut_bars(source, target, {1: [(2, 3)], 2: [(4, 4)]})


# -- marking differences ------------------------------------------------------------------
def test_the_named_note_is_coloured_and_nothing_else(tmp_path: Path) -> None:
    from fractions import Fraction

    bars = [bar_xml([chord(note_xml("G4", F_TRUMPET, eid="g"))]),
            bar_xml([chord(note_xml("F4", F_TRUMPET, eid="f"))])]
    source = write_mscz(tmp_path / "m.mscz", score_xml([("1", F_TRUMPET)], [bars]))
    target = tmp_path / "marked.mscz"
    # bar 2, the written F4 (MIDI 65); a second mark names a note that is not there
    report = file_tools.mark_notes(source, target, [
        {"part": 0, "staff": 1, "bar": 2, "offset": Fraction(0), "midis": {65},
         "colour": (220, 0, 0)},
        {"part": 0, "staff": 1, "bar": 1, "offset": Fraction(0), "midis": {70},
         "colour": (220, 0, 0)}])
    assert report.changes == [{"notes_coloured": 1}]
    assert report.notes and "1 difference" in report.notes[0]
    notes = list(read_back(target).iter("Note"))
    assert notes[0].find("color") is None
    colour = notes[1].find("color")
    assert colour is not None and (colour.get("r"), colour.get("g"), colour.get("b")) == \
        ("220", "0", "0")


# -- practice tempo -------------------------------------------------------------------------
def test_a_score_without_a_tempo_gets_one_at_the_scaled_default(tmp_path: Path) -> None:
    bars = [bar_xml([chord(note_xml("C5", C_TRUMPET, eid="c"))]), bar_xml(["rest"])]
    source = write_mscz(tmp_path / "t.mscz", score_xml([("1", C_TRUMPET)], [bars]))
    report = file_tools.scale_tempo(source, tmp_path / "slow.mscz", 0.75)
    assert report.changes == [{"tempo_marks_scaled": 1, "factor": 0.75}]
    [tempo] = list(read_back(tmp_path / "slow.mscz").iter("Tempo"))
    assert tempo.findtext("tempo") == "1.5" and tempo.findtext("followText") == "0"


def test_every_tempo_change_keeps_its_proportion(tmp_path: Path) -> None:
    def tempo(value: str) -> str:
        return f"<Tempo><tempo>{value}</tempo><followText>1</followText><text>x</text></Tempo>"
    bars = [bar_xml([chord(note_xml("C5", C_TRUMPET, eid="c"))], extra=tempo("2.2")),
            bar_xml(["rest"], extra=tempo("1.6"))]
    part = score_xml([("1", C_TRUMPET)], [bars], initial_part="1")
    source = write_mscz(tmp_path / "t.mscz", score_xml([("1", C_TRUMPET)], [bars]),
                        {"0_Tromba": part})
    file_tools.scale_tempo(source, tmp_path / "half.mscz", 0.5)
    for member in ("Prova.mscx", "Excerpts/0_Tromba/0_Tromba.mscx"):
        tempos = list(read_back(tmp_path / "half.mscz", member).iter("Tempo"))
        assert [t.findtext("tempo") for t in tempos] == ["1.1", "0.8"]
        assert {t.findtext("followText") for t in tempos} == {"0"}


def test_a_slur_over_the_bars_taken_out_is_brought_nearer(tmp_path: Path) -> None:
    """Both its ends stay, so the bars between them are fewer, in score and part."""
    start = ('<Spanner type="Slur"><Slur/><next><location><measures>3</measures>'
             "</location></next></Spanner>")
    end = ('<Spanner type="Slur"><prev><location><measures>-3</measures>'
           "</location></prev></Spanner>")

    def slurred(name: str, eid: str, extra: str = "") -> str:
        return f"<Chord><durationType>half</durationType>{extra}" \
               f"{note_xml(name, C_TRUMPET, eid=eid)}</Chord>"

    bars = [bar_xml([slurred("C5", "s0", start)]), bar_xml([slurred("D5", "s1")]),
            bar_xml([slurred("E5", "s2")]), bar_xml([slurred("F5", "s3", end)])]
    source = write_mscz(tmp_path / "slur.mscz", score_xml([("1", C_TRUMPET)], [bars]),
                        {"0_Tromba": score_xml([("1", C_TRUMPET)], [bars], initial_part="1")})
    target = tmp_path / "out.mscz"
    file_tools.delete_bars(source, target, 2, 3)
    for member in ("Prova.mscx", "Excerpts/0_Tromba/0_Tromba.mscx"):
        first, last = read_back(target, member).find("Score/Staff").findall("Measure")
        assert first.findtext(".//Spanner/next/location/measures") == "1"
        assert last.findtext(".//Spanner/prev/location/measures") == "-1"


def test_a_part_holding_two_staves_loses_the_bars_on_both(tmp_path: Path) -> None:
    """A part can show a hidden copy of another part beside its own staff."""
    def rests(prefix: str) -> list[str]:
        return [bar_xml(["rest"], measure=f"<eid>{prefix}{i}</eid>") for i in range(4)]

    main = score_xml([("1", C_TRUMPET), ("2", BB_TRUMPET)], [rests("a"), rests("b")])
    part = score_xml([("2", BB_TRUMPET), ("1", C_TRUMPET)], [rests("b"), rests("a")],
                     initial_part="2", vbox=False)
    source = write_mscz(tmp_path / "two.mscz", main, {"Tr": part})
    target = tmp_path / "out.mscz"
    file_tools.cut_bars(source, target, {1: [(2, 2)], 2: [(4, 4)]})
    staves = read_back(target, "Excerpts/Tr/Tr.mscx").find("Score").findall("Staff")
    # the part's first staff is part 2's, which lost bar 4; its second is part 1's
    assert [[m.findtext("eid") for m in s.findall("Measure")] for s in staves] == [
        ["b0", "b1", "b2"], ["a0", "a2", "a3"]]


def test_a_new_key_is_the_key_its_bars_are_read_in(tmp_path: Path) -> None:
    """In C, then in D from bar 3: an F sharp after an F natural is a cancellation
    in D, though the opening key has no sharp, and the bar with the new key
    signature asks for no courtesy sign."""
    key = "<KeySig><concertKey>2</concertKey></KeySig>"
    bars = [bar_xml([chord(note_xml("F#4", C_TRUMPET, eid="c1",
                                    accidental="accidentalSharp"))]),
            bar_xml([chord(note_xml("F4", C_TRUMPET, eid="c2",
                                    accidental="accidentalNatural"))]),
            bar_xml([chord(note_xml("F#4", C_TRUMPET, eid="c3"))], head=key),
            bar_xml([chord(note_xml("F4", C_TRUMPET, eid="c4",
                                    accidental="accidentalNatural"))]),
            bar_xml([chord(note_xml("F#4", C_TRUMPET, eid="c5"))])]
    path = write_mscz(tmp_path / "d.mscz", score_xml([("1", C_TRUMPET)], [bars]))
    with ScoreFile.open(path) as sf:
        assert sf.written_keys(sf.staff_element(1)) == [0, 0, 2, 2, 2]
        assert [n.bar for n in file_tools.cancellations(sf, sf.staff("1"))] == [5]


def test_a_file_that_is_not_a_mscz_is_a_score_file_error(tmp_path: Path) -> None:
    broken = tmp_path / "broken.mscz"
    broken.write_text("not a zip")
    with pytest.raises(ScoreFileError, match="not a readable MuseScore file"):
        ScoreFile.open(broken)
