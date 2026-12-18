"""A tuplet's number printed on the side the page prints it, from the notation to the .mscz."""

from __future__ import annotations

import zipfile
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.models import MeasureSpec, PartSpec, ScoreSpec
from src.score.compare import compare
from src.score.musicxml import score_to_musicxml, write_musicxml
from src.score.musicxml_import import score_from_musicxml
from src.score.notation import format_voice, measure_events
from src.score.renderer import MuseScoreRenderer
from src.score.tuplets import TupletDisplay, read_display, restore
from tests.conftest import build_score, real_musescore

#: A drum fill as a copyist writes it: stems down, the 3 over the heads.
FILL = "c5:1/4d c5:1/4d {3:2u c5:1/8d c5:1/8d c5:1/8d} {3:2 c5:1/8d c5:1/8d c5:1/8d}"


def one_bar(line: str) -> ScoreSpec:
    score = build_score(instruments=["flute"], measures=1, document_id="side")
    score.parts[0].measures[0].events = measure_events(line, "m1")
    return score


def test_the_header_letter_puts_the_number_above_or_below() -> None:
    events = measure_events("{3:2u c5:1/8 d5:1/8 e5:1/8} {3:2d c5:1/8 d5:1/8 e5:1/8} "
                            "{3:2 c5:1/8 d5:1/8 e5:1/8} r:1/8 r:1/8 r:1/4", "m")
    sides = [event.tuplet.placement if event.tuplet else "-" for event in events]
    assert sides == ["above"] * 3 + ["below"] * 3 + [None] * 3 + ["-"] * 3
    line, left = format_voice(events)
    assert line.startswith("{3:2u c5:1/8 d5:1/8 e5:1/8} {3:2d c5:1/8") and not left
    assert "{3:2 c5:1/8" in line


def test_musicxml_states_the_side_once_and_reads_it_back_on_every_note() -> None:
    written = score_to_musicxml(one_bar(FILL))
    marks = ET.fromstring(written.split("\n", 2)[2]).findall(".//notations/tuplet")
    assert [(m.get("type"), m.get("placement")) for m in marks] == [
        ("start", "above"), ("stop", None), ("start", None), ("stop", None)]
    back = score_from_musicxml(written).parts[0].measures[0].events
    assert [e.tuplet.placement for e in back if e.tuplet] == ["above"] * 3 + [None] * 3
    assert "{3:2u " in format_voice(back)[0]


def test_a_number_moved_to_the_other_side_is_a_marks_change() -> None:
    def scored(line: str) -> ScoreSpec:
        return ScoreSpec(document_id="s", title="s", parts=[PartSpec(
            id="P1", name="Batteria",
            measures=[MeasureSpec(number=1, events=measure_events(line, "m"))])])
    result = compare(scored(FILL.replace("{3:2u", "{3:2")), scored(FILL))
    assert [(c["kind"], c["first"], c["second"]) for c in result["changes"]] == [
        ("MARKS", [], ["tuplet:above"])]


def test_the_display_is_found_by_part_bar_staff_and_moment(tmp_path: Path) -> None:
    source = write_musicxml(one_bar(FILL), tmp_path / "fill.musicxml")
    assert read_display(source) == [TupletDisplay(part=0, bar=0, staff=1, at=Fraction(1, 2),
                                                  direction="up", bracket=None, number=None)]


def converted(tmp_path: Path) -> Path:
    """What MuseScore makes of the fill: two tuplets, and nothing about how they print."""
    tuplet = ("<Tuplet><normalNotes>2</normalNotes><actualNotes>3</actualNotes>"
              "<baseNote>eighth</baseNote><Number><style>tuplet</style><text>3</text>"
              "</Number></Tuplet>")
    chord = "<Chord><durationType>{}</durationType><Note><pitch>72</pitch><tpc>14</tpc></Note></Chord>"
    group = tuplet + chord.format("eighth") * 3 + "<endTuplet/>"
    voice = ("<voice><TimeSig><sigN>4</sigN><sigD>4</sigD></TimeSig>"
             + chord.format("quarter") * 2 + group + group + "</voice>")
    document = ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
                '<Part id="1"><Staff id="1"/><Instrument id="flute"><longName>Flauto</longName>'
                '</Instrument></Part><Staff id="1"><Measure>' + voice
                + "</Measure></Staff></Score></museScore>")
    path = tmp_path / "fill.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("fill.mscx", document)
    return path


def directions(path: Path) -> list[str | None]:
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("fill.mscx"))
    return [t.findtext("direction") for t in root.iter("Tuplet")]


def test_the_side_is_written_into_the_tuplet_that_starts_there(tmp_path: Path) -> None:
    score = converted(tmp_path)
    displays = [TupletDisplay(part=0, bar=0, staff=1, at=Fraction(1, 2), direction="up",
                              bracket="2", number=None),
                TupletDisplay(part=0, bar=0, staff=1, at=Fraction(3, 8), direction="down",
                              bracket=None, number=None)]
    assert restore(score, displays) == {"restored": 1, "not_found": 1}
    assert directions(score) == ["up", None]
    with zipfile.ZipFile(score) as archive:
        first = ET.fromstring(archive.read("fill.mscx")).find(".//Tuplet")
    assert first is not None and first.findtext("bracketType") == "2"


MUSESCORE = real_musescore()


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_the_score_musescore_writes_keeps_the_side(tmp_path: Path) -> None:
    """MuseScore's own import drops the side; the export puts it back."""
    source = write_musicxml(one_bar(FILL), tmp_path / "fill.musicxml")
    result = MuseScoreRenderer()._export_sync(source, tmp_path / "fill.mscx")
    assert result["tuplets"] == {"restored": 1, "not_found": 0}
    root = ET.parse(tmp_path / "fill.mscx").getroot()
    assert [t.findtext("direction") for t in root.iter("Tuplet")] == ["up", None]
