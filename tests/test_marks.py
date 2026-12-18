"""Changing the marks of an existing .mscz, on generated files only (no MuseScore)."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.score.marks import MarksError, edit_marks
from src.score.mscore_file import ScoreFile


def _bar(head: str = "") -> str:
    notes = "".join(f"<Chord><durationType>quarter</durationType><Note><pitch>{p}</pitch>"
                    f"<tpc>{t}</tpc></Note></Chord>" for p, t in ((72, 14), (74, 16)))
    return f"<Measure><voice>{head}{notes}</voice></Measure>"


def _score(tmp_path: Path, heads: list[str]) -> Path:
    bars = [_bar(head) for head in heads]
    bars[0] = bars[0].replace("<voice>", "<voice><TimeSig><sigN>2</sigN><sigD>4</sigD>"
                                         "</TimeSig>", 1)
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
            '<Division>480</Division><Part id="1"><Staff><StaffType group="pitched"/>'
            "</Staff><Instrument><longName>Violino</longName></Instrument></Part>"
            f'<Staff id="1">{"".join(bars)}</Staff></Score></museScore>')
    path = tmp_path / "s.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("s.mscx", body)
    return path


NUMBERS = {str(n): n for n in range(1, 5)}


def test_a_playing_technique_written_from_words_is_still_a_text(tmp_path: Path) -> None:
    """"pizz." is written as the palette's technique; it can be moved, re-worded
    (back to plain words when they name none) and removed as the text it is."""
    with ScoreFile.open(_score(tmp_path, ["", "", "", ""])) as sf:
        edit_marks(sf, "1", [{"action": "add", "mark": "text", "bar": 1, "text": "pizz."}],
                   NUMBERS)
        edit_marks(sf, "1", [{"action": "move", "mark": "text", "bar": 1, "text": "pizz.",
                              "to_bar": 2}], NUMBERS)
        bars = sf.bars(sf.staff_element(1))
        assert bars[0].find(".//PlayTechAnnotation") is None
        moved = bars[1].find("voice/PlayTechAnnotation")
        assert moved is not None and moved.findtext("playTechType") == "pizzicato"
        edit_marks(sf, "1", [{"action": "change", "mark": "text", "bar": 2, "text": "pizz.",
                              "new_text": "dolce"}], NUMBERS)
        words = bars[1].find("voice/StaffText")
        assert words is not None and words.find("playTechType") is None
        edit_marks(sf, "1", [{"action": "change", "mark": "text", "bar": 2, "text": "dolce",
                              "new_text": "arco"}], NUMBERS)
        assert bars[1].find("voice/PlayTechAnnotation") is not None
        edit_marks(sf, "1", [{"action": "remove", "mark": "text", "bar": 2, "text": "arco"}],
                   NUMBERS)
        assert bars[1].find(".//PlayTechAnnotation") is None


def test_an_ending_in_a_bar_named_by_its_position_ends_in_that_bar(tmp_path: Path) -> None:
    """Where the numbering starts again the bar is named by its position; an ending
    with no ``to_bar`` ends in it, and ``to_position`` names an end the same way."""
    numbers = {"1": None, "2": None}             # bars 1 and 2 are numbered twice
    with ScoreFile.open(_score(tmp_path, ["", "", "", ""])) as sf:
        report = edit_marks(sf, "1", [
            {"action": "add", "mark": "ending", "position": 3, "text": "1."},
            {"action": "add", "mark": "hairpin", "value": "crescendo", "position": 1,
             "to_position": 2, "to_beat": "1/4"},
        ], numbers)
        assert [c["added"] for c in report.changes] == ["ending", "hairpin"]
        bars = sf.bars(sf.staff_element(1))
        volta = bars[2].find("voice/Spanner[@type='Volta']")
        assert volta is not None and volta.find("next/location/measures").text == "1"
        hairpin = bars[0].find("voice/Spanner[@type='HairPin']")
        assert hairpin.findtext("next/location/measures") == "1"


def test_a_changed_dynamic_plays_at_its_own_loudness(tmp_path: Path) -> None:
    """MuseScore writes the loudness on the dynamic; left there, an ff changed
    from a p would still play p. Taken off, MuseScore gives the ff its own."""
    dynamic = "<Dynamic><subtype>p</subtype><velocity>49</velocity></Dynamic>"
    with ScoreFile.open(_score(tmp_path, [dynamic, "", "", ""])) as sf:
        edit_marks(sf, "1", [{"action": "change", "mark": "dynamic", "bar": 1, "value": "p",
                              "new_value": "ff"}], NUMBERS)
        changed = sf.bars(sf.staff_element(1))[0].find("voice/Dynamic")
        assert changed.findtext("subtype") == "ff" and changed.find("velocity") is None
        with pytest.raises(MarksError) as refused:
            edit_marks(sf, "1", [{"action": "change", "mark": "dynamic", "bar": 1,
                                  "value": "ff", "new_value": "fortissimo"}], NUMBERS)
        assert "not a dynamic" in refused.value.problems[0]["problem"]
        assert ET.tostring(changed).count(b"ff") == 1


def _resting(staves: list[tuple[str, str, str]]) -> str:
    """Four 2/4 bars, the middle two collapsed into one rest whose display holds a
    copy of the p at its head: (part id, name, the p's eid and its link) a staff."""
    parts, music = [], []
    for number, (part, name, ids) in enumerate(staves, start=1):
        eid, link = ids.split("/")
        linked = f"<linkedTo>{link}</linkedTo>" if link else ""
        dynamic = f"<Dynamic><eid>{eid}</eid>{linked}<subtype>p</subtype></Dynamic>"
        rest = "<Rest><durationType>measure</durationType><duration>2/4</duration></Rest>"
        cached = (f'<Measure len="4/4"><multiMeasureRest>2</multiMeasureRest><voice>'
                  f"<Dynamic><eid>c{eid}</eid><linkedTo>{eid}</linkedTo><subtype>p</subtype>"
                  "</Dynamic><Rest><durationType>measure</durationType><duration>4/4"
                  "</duration></Rest></voice></Measure>")
        bars = [_bar().replace("<voice>", "<voice><TimeSig><sigN>2</sigN><sigD>4</sigD>"
                               "</TimeSig>", 1),
                f"<Measure><voice>{dynamic}{rest}</voice></Measure>", cached,
                f"<Measure><voice>{rest}</voice></Measure>", _bar()]
        parts.append(f'<Part id="{part}"><Staff><StaffType group="pitched"/></Staff>'
                     f"<Instrument><longName>{name}</longName></Instrument></Part>")
        music.append(f'<Staff id="{number}">{"".join(bars)}</Staff>')
    initial = f"<initialPartId>{staves[0][0]}</initialPartId>" if len(staves) == 1 else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
            f'{initial}<Division>480</Division>{"".join(parts)}{"".join(music)}'
            "</Score></museScore>")


def test_the_multi_bar_rests_are_made_again_where_a_mark_changed(tmp_path: Path) -> None:
    """The display of a collapsed rest keeps a copy of the marks at its head, and
    MuseScore draws the copy: an ff changed from a p there would still show p. So
    the display goes from every document the change was made in, for MuseScore to
    make again; the viola's part, which the change did not touch, keeps its own."""
    path = tmp_path / "s.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("s.mscx", _resting([("1", "Violino", "v/"), ("2", "Viola", "a/")]))
        archive.writestr("Excerpts/Violino/Violino.mscx", _resting([("1", "Violino", "pv/v")]))
        archive.writestr("Excerpts/Viola/Viola.mscx", _resting([("2", "Viola", "pa/a")]))
    with ScoreFile.open(path) as sf:
        edit_marks(sf, "1", [{"action": "change", "mark": "dynamic", "bar": 2, "value": "p",
                              "new_value": "ff"}], NUMBERS)
        collapsed = {name: len(document.root.findall(".//multiMeasureRest"))
                     for name, document in [("score", sf.main), *sf.parts.items()]}
        assert collapsed == {"score": 0, "Violino": 0, "Viola": 1}
        for document in (sf.main, sf.parts["Violino"]):
            violin = sf.bars(document.score.find("Staff"))
            assert len(violin) == 4
            assert [d.findtext("subtype") for d in violin[1].iter("Dynamic")] == ["ff"]
        assert [d.findtext("subtype") for d in sf.main.root.iter("Dynamic")] == ["ff", "p"]
