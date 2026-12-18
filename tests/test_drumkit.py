"""Changing how a drum kit writes its sounds in an existing .mscz, on generated files."""

from __future__ import annotations

import os
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.score.drumkit import KitSound, SoundSwap, set_drum_kit
from src.score.mscore_file import ScoreFileError
from tests.conftest import real_musescore

PART = "Excerpts/0_Batteria/0_Batteria.mscx"
KIT = {36: ("Bass Drum", 7, "normal", 2), 37: ("Snare Rim", 3, "cross", 1),
       38: ("Snare", 3, "normal", 1), 42: ("Closed Hi-Hat", -1, "cross", 1)}
TPC = {36: 14, 37: 21, 38: 16, 42: 20}


def kit() -> str:
    return "".join(f'<Drum pitch="{p}"><head>{h}</head><line>{line}</line><voice>0</voice>'
                   f"<name>{n}</name><stem>{s}</stem></Drum>"
                   for p, (n, line, h, s) in KIT.items())


def stroke(pitch: int, *, stem: str = "down") -> str:
    head = f"<head>{KIT[pitch][2]}</head>" if KIT[pitch][2] != "normal" else ""
    return (f"<Chord><durationType>quarter</durationType><StemDirection>{stem}"
            f"</StemDirection><Note><pitch>{pitch}</pitch><tpc>{TPC[pitch]}</tpc>{head}"
            "</Note></Chord>")


def groove(back: int) -> str:
    """A 4/4 bar: bass drum on 1 and 3, ``back`` on 2 and 4."""
    return "<Measure><voice>" + "".join(stroke(p) for p in (36, back, 36, back)) \
        + "</voice></Measure>"


def document(bars: list[str], *, part: bool = False) -> str:
    head = "<TimeSig><sigN>4</sigN><sigD>4</sigD></TimeSig>"
    first = bars[0].replace("<voice>", f"<voice>{head}", 1)
    initial = "<initialPartId>1</initialPartId>" if part else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
            f"{initial}<Division>480</Division>"
            '<Part id="1"><Staff><StaffType group="percussion"/></Staff>'
            f'<Instrument id="percussion"><longName>Batteria</longName>{kit()}'
            "</Instrument></Part>"
            '<Staff id="1">' + first + "".join(bars[1:]) + "</Staff></Score></museScore>")


def write(path: Path, bars: list[str], *, with_part: bool = True) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Prova.mscx", document(bars))
        if with_part:
            archive.writestr(PART, document(bars, part=True))
    return path


def read(path: Path, member: str = "Prova.mscx") -> ET.Element:
    with zipfile.ZipFile(path) as archive:
        return ET.fromstring(archive.read(member))


def drum(root: ET.Element, pitch: int) -> ET.Element:
    found = root.find(f".//Instrument/Drum[@pitch='{pitch}']")
    assert found is not None
    return found


def notes(root: ET.Element, pitch: int) -> list[ET.Element]:
    return [n for n in root.iter("Note") if n.findtext("pitch") == str(pitch)]


def score(tmp_path: Path) -> Path:
    return write(tmp_path / "s.mscz", [groove(37), groove(37), groove(38), groove(38)])


def test_a_sound_moves_in_the_kit_and_every_note_moves_with_it(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = set_drum_kit(score(tmp_path), target, "Batteria",
                          [KitSound(sound="Bass Drum", line=9)])
    for member in ("Prova.mscx", PART):
        root = read(target, member)
        assert drum(root, 36).findtext("line") == "9", member
        # the notes carry no line of their own: they follow the kit
        assert all(n.find("line") is None for n in notes(root, 36))
    assert [c["in"] for c in report.changes] == ["score", "0_Batteria"]


def test_a_new_head_reaches_the_notes_that_stored_the_old_one(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    set_drum_kit(score(tmp_path), target, "1", [KitSound(sound="37", head="normal")])
    root = read(target)
    assert drum(root, 37).findtext("head") == "normal"
    assert all(n.find("head") is None for n in notes(root, 37))
    set_drum_kit(target, tmp_path / "back.mscz", "1", [KitSound(sound="Snare Rim",
                                                                 head="cross", stem="up")])
    back = read(tmp_path / "back.mscz")
    assert [n.findtext("head") for n in notes(back, 37)] == ["cross"] * 4
    rims = [c for c in back.iter("Chord") if c.find("Note/pitch").text == "37"]
    assert {c.findtext("StemDirection") for c in rims} == {"up"}
    assert drum(back, 37).findtext("stem") == "1"


def test_strokes_are_written_as_another_sound_over_a_range_of_bars(tmp_path: Path) -> None:
    """A word under the staff changes the sound: the snare from bar 3 on becomes the rim."""
    target = tmp_path / "out.mscz"
    report = set_drum_kit(score(tmp_path), target, "Batteria", [],
                          [SoundSwap(from_sound="Snare", to_sound="Snare Rim", first_bar=3)])
    root = read(target)
    assert notes(root, 38) == []
    rims = notes(root, 37)
    assert len(rims) == 8
    assert {n.findtext("head") for n in rims} == {"cross"}
    assert {n.findtext("tpc") for n in rims} == {"21"}
    swap = [c for c in report.changes if "swapped" in c]
    assert swap[0] == {"in": "score", "swapped": [38, 37], "bars": [3, 4], "notes": 4}


def test_a_sound_the_kit_lacks_is_added_in_pitch_order(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    set_drum_kit(score(tmp_path), target, "Batteria",
                 [KitSound(sound="45", line=5, name="Low Tom")])
    root = read(target)
    tom = drum(root, 45)
    assert (tom.findtext("name"), tom.findtext("line"), tom.findtext("head"),
            tom.findtext("stem")) == ("Low Tom", "5", "normal", "2")
    order = [int(d.get("pitch")) for d in root.iter("Drum")]
    assert order == sorted(order)


def test_mistakes_are_refused_before_anything_is_written(tmp_path: Path) -> None:
    source = score(tmp_path)
    target = tmp_path / "out.mscz"
    with pytest.raises(ScoreFileError, match="no sound 'Cowbell'"):
        set_drum_kit(source, target, "Batteria", [KitSound(sound="Cowbell", line=1)])
    with pytest.raises(ScoreFileError, match="stem"):
        set_drum_kit(source, target, "Batteria", [KitSound(sound="36", stem="sideways")])
    with pytest.raises(ScoreFileError, match="bars 5-4"):
        set_drum_kit(source, target, "Batteria", [],
                     [SoundSwap(from_sound="38", to_sound="37", first_bar=5)])
    with pytest.raises(ScoreFileError, match="at least one"):
        set_drum_kit(source, target, "Batteria", [])
    assert not target.exists()


MUSESCORE = real_musescore()


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_musescore_keeps_the_changed_kit(tmp_path: Path) -> None:
    assert MUSESCORE is not None
    target = tmp_path / "out.mscz"
    set_drum_kit(write(tmp_path / "s.mscz", [groove(37), groove(38)], with_part=False),
                 target, "Batteria", [KitSound(sound="Bass Drum", line=9),
                                      KitSound(sound="45", line=5, name="Low Tom")],
                 [SoundSwap(from_sound="38", to_sound="37")])
    resaved = tmp_path / "resaved.mscx"
    environment = dict(os.environ)
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")
    subprocess.run([MUSESCORE, "-o", str(resaved), str(target)], capture_output=True,
                   timeout=600, env=environment, check=False)
    root = ET.parse(resaved).getroot()
    assert drum(root, 36).findtext("line") == "9"
    assert drum(root, 45).findtext("name") == "Low Tom"
    assert notes(root, 38) == [] and len(notes(root, 37)) == 4
